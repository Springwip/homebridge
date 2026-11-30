"""End-to-end check with a real HomeKit controller over the network.

Pairs with a running Adaptive HomeKit bridge using ``aiohomekit`` (the HAP
controller library used by Home Assistant's HomeKit Controller integration),
then does what the Apple Home app does when you open a light's settings and
switch *Adaptive Lighting* on.

It intentionally does NOT import the integration: TLV payloads are built with
an independent minimal encoder.

Usage (in a venv with ``pip install aiohomekit``)::

    python hap_controller_e2e.py pair --state <bridge .hap.json> --setup-uri X-HM://... --port 21180
    python hap_controller_e2e.py enable  (saved pairing: switch Adaptive Lighting on)
    python hap_controller_e2e.py check [--manual]  (saved pairing: verify, e.g. after a restart)
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
from pathlib import Path
import struct
import sys
import time
from types import SimpleNamespace

from aiohomekit.characteristic_cache import CharacteristicCacheMemory
from aiohomekit.controller.ip.discovery import IpDiscovery
from aiohomekit.controller.ip.pairing import IpPairing
from aiohomekit.model.categories import Categories
from aiohomekit.model.feature_flags import FeatureFlags
from aiohomekit.model.status_flags import StatusFlags
from aiohomekit.zeroconf import HomeKitService

PAIRING_FILE = Path(__file__).with_name(".e2e_pairing.json")
LIGHTBULB = "00000043-0000-1000-8000-0026BB765291"
CT = "000000CE-0000-1000-8000-0026BB765291"
BRIGHTNESS = "00000008-0000-1000-8000-0026BB765291"
ON = "00000025-0000-1000-8000-0026BB765291"
CONTROL = "00000143-0000-1000-8000-0026BB765291"
SUPPORTED = "00000144-0000-1000-8000-0026BB765291"
COUNT = "0000024B-0000-1000-8000-0026BB765291"
EPOCH_2001_MS = 978_307_200_000


# ------------------------------------------------------------ minimal TLV8
def tlv(*pairs) -> bytes:
    out = b""
    for tag, value in zip(pairs[::2], pairs[1::2], strict=True):
        if isinstance(value, int):
            value = bytes([value])
        if isinstance(value, list):
            out += b"\x00\x00".join(bytes([tag, len(v)]) + v for v in value)
        else:
            out += bytes([tag, len(value)]) + value
    return out


def untlv(data: bytes) -> dict[int, list[bytes]]:
    out: dict[int, list[bytes]] = {}
    i = 0
    while i < len(data):
        tag, length = data[i], data[i + 1]
        if tag or length:
            out.setdefault(tag, []).append(data[i + 2 : i + 2 + length])
        i += 2 + length
    return out


def u(value: int) -> bytes:
    for size in (1, 2, 4, 8):
        if value < 1 << (8 * size):
            return value.to_bytes(size, "little")
    raise ValueError


def enable_payload(ct_iid: int, bri_iid: int) -> str:
    """What Apple Home writes when Adaptive Lighting is switched on."""
    start = int(time.time() * 1000) - EPOCH_2001_MS
    params = tlv(1, bytes(range(16)), 2, start.to_bytes(8, "little"))
    temps = [(370, -0.4), (300, -0.5), (220, -0.6), (180, -0.7), (250, -0.5), (370, -0.4)]
    entries = []
    for index, (temp, factor) in enumerate(temps):
        entry = tlv(
            1,
            struct.pack("<f", factor),
            2,
            struct.pack("<f", temp),
            3,
            u(0 if index == 0 else 4 * 3_600_000),
        )
        if index:
            entry += tlv(4, u(0))
        entries.append(entry)
    curve = tlv(
        1, entries, 2, u(bri_iid), 3, tlv(1, struct.pack("<I", 10), 2, struct.pack("<I", 100))
    )
    config = tlv(
        1,
        u(ct_iid),
        2,
        params,
        3,
        1,
        5,
        curve,
        6,
        struct.pack("<H", 60000),
        8,
        struct.pack("<I", 600000),
    )
    return base64.b64encode(tlv(2, tlv(1, config))).decode()


def make_controller() -> SimpleNamespace:
    """The minimum of an aiohomekit Controller needed for IP pairings."""
    return SimpleNamespace(pairings={}, _char_cache=CharacteristicCacheMemory())


def pin_from_setup_uri(uri: str) -> str:
    """Decode the setup code from an X-HM:// URI (what the QR code contains)."""
    payload = int(uri.removeprefix("X-HM://")[:9], 36)
    code = f"{payload & 0x7FFFFFF:08d}"
    return f"{code[:3]}-{code[3:5]}-{code[5:]}"


def find(accessories, aid_filter=None):
    """Yield (aid, name, {type: char}) for every Lightbulb service."""
    for acc in accessories:
        for service in acc["services"]:
            if service["type"] not in (LIGHTBULB, "43"):
                continue
            chars = {}
            for char in service["characteristics"]:
                full = (
                    char["type"]
                    if "-" in char["type"]
                    else f"{int(char['type'], 16):08X}-0000-1000-8000-0026BB765291"
                )
                chars[full] = char
            name = next(
                (
                    c.get("value")
                    for s in acc["services"]
                    for c in s["characteristics"]
                    if c["type"] in ("23", "00000023-0000-1000-8000-0026BB765291")
                ),
                "?",
            )
            yield acc["aid"], name, chars


def check(condition: bool, message: str) -> None:
    print(("  PASS " if condition else "  FAIL ") + message)
    if not condition:
        check.failed = True  # type: ignore[attr-defined]


check.failed = False  # type: ignore[attr-defined]


async def put(pairing: IpPairing, aid: int, iid: int, value, response: bool = False):
    body = {"aid": aid, "iid": iid, "value": value}
    if response:
        body["r"] = True
    return await pairing.connection.put_json("/characteristics", {"characteristics": [body]})


async def get(pairing: IpPairing, aid: int, iid: int):
    result = await pairing.get_characteristics([(aid, iid)])
    return result[(aid, iid)].get("value")


async def do_pair(args) -> IpPairing:
    state = json.loads(Path(args.state).read_text())
    description = HomeKitService(
        name="Adaptive bridge",
        id=state["mac"],
        model="Bridge",
        feature_flags=FeatureFlags(0),
        status_flags=StatusFlags.UNPAIRED,
        config_num=state.get("config_version", 1),
        state_num=1,
        category=Categories.BRIDGE,
        protocol_version="1.1",
        type="_hap._tcp.local.",
        address="127.0.0.1",
        addresses=["127.0.0.1"],
        port=args.port,
    )
    controller = make_controller()
    discovery = IpDiscovery(controller, description)
    finish = await discovery.async_start_pairing("e2e")
    pin = pin_from_setup_uri(args.setup_uri)
    pairing = await finish(pin)
    PAIRING_FILE.write_text(json.dumps(pairing.pairing_data))
    print(f"Paired with bridge {state['mac']} using setup code {pin}")
    return pairing


async def run(args) -> int:
    if args.mode == "pair":
        pairing = await do_pair(args)
    else:
        pairing = IpPairing(make_controller(), json.loads(PAIRING_FILE.read_text()))
    accessories = await pairing.list_accessories_and_characteristics()
    lights = list(find(accessories))
    print(f"\nAccessory database: {len(accessories)} accessories, {len(lights)} lightbulbs")
    for aid, name, chars in lights:
        al = {CONTROL, SUPPORTED, COUNT} <= chars.keys()
        print(
            f"\n[{aid}] {name}: Adaptive Lighting characteristics {'present' if al else 'absent'}"
        )
        if not al:
            check(
                CT not in chars or BRIGHTNESS not in chars,
                "no AL offered on a light without CT+brightness",
            )
            continue
        control = chars[CONTROL]
        check(
            set(control["perms"]) >= {"pr", "pw", "wr"} and control["format"] == "tlv8",
            "TransitionControl perms pr/pw/wr, tlv8",
        )
        ct_iid, bri_iid = chars[CT]["iid"], chars[BRIGHTNESS]["iid"]
        supported = untlv(base64.b64decode(await get(pairing, aid, chars[SUPPORTED]["iid"])))
        configs = [untlv(item) for item in supported[1]]
        check(
            {(int.from_bytes(c[1][0], "little"), c[2][0][0]) for c in configs}
            == {(bri_iid, 1), (ct_iid, 2)},
            "SupportedTransitionConfiguration advertises Brightness + ColorTemperature",
        )

        if args.mode in ("pair", "enable"):
            await put(pairing, aid, chars[ON]["iid"], 1)  # iOS sends 1 / 0
            await put(pairing, aid, bri_iid, 50)
            result = await put(
                pairing, aid, control["iid"], enable_payload(ct_iid, bri_iid), response=True
            )
            entry = result["characteristics"][0]
            check(entry["status"] == 0, f"enable write accepted (status {entry['status']})")
            reply = untlv(base64.b64decode(entry.get("value", "")))
            status = untlv(untlv(reply[2][0])[1][0]) if 2 in reply else {}
            check(
                int.from_bytes(status.get(1, [b"\x00"])[0], "little") == ct_iid,
                "write response references the ColorTemperature iid",
            )
            await asyncio.sleep(1.5)

        count = await get(pairing, aid, chars[COUNT]["iid"])
        check(count == 1, f"ActiveTransitionCount == 1 (got {count})")
        read_back = await get(pairing, aid, control["iid"])
        check(bool(read_back), "TransitionControl read returns the active transition")
        ct = await get(pairing, aid, ct_iid)
        print(f"  info: ColorTemperature now {ct} mired at 50% brightness")
        check(
            chars[CT]["minValue"] <= ct <= chars[CT]["maxValue"],
            "temperature within the light's range",
        )

        if args.mode == "check" and args.manual:
            await put(pairing, aid, chars[ON]["iid"], 0)  # exactly what iOS sends
            await asyncio.sleep(1.5)
            check(
                not await get(pairing, aid, chars[ON]["iid"]),
                "turning off (On = 0) switches the light off",
            )
            check(
                await get(pairing, aid, chars[COUNT]["iid"]) == 1,
                "Adaptive Lighting stays enabled while off",
            )
            await put(pairing, aid, chars[ON]["iid"], 1)
            await asyncio.sleep(1.5)
            check(
                bool(await get(pairing, aid, chars[ON]["iid"])),
                "turning on (On = 1) switches the light on",
            )
            if args.expect_brightness is not None:
                level = await get(pairing, aid, chars[BRIGHTNESS]["iid"])
                check(
                    level == args.expect_brightness,
                    f"Adaptive Brightness applied at turn on ({level} %, "
                    f"expected {args.expect_brightness} %)",
                )

            await put(pairing, aid, ct_iid, 300)
            await asyncio.sleep(0.5)
            count = await get(pairing, aid, chars[COUNT]["iid"])
            check(count == 0, "manual colour temperature write turns Adaptive Lighting off")

    await pairing.close()
    print("\nRESULT:", "FAILED" if check.failed else "ALL CHECKS PASSED")  # type: ignore[attr-defined]
    return 1 if check.failed else 0  # type: ignore[attr-defined]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["pair", "enable", "check"])
    parser.add_argument("--state")
    parser.add_argument("--port", type=int, default=21180)
    parser.add_argument("--setup-uri", help="X-HM://... printed by the bridge / in the QR code")
    parser.add_argument("--manual", action="store_true", help="also test the manual override")
    parser.add_argument(
        "--expect-brightness", type=int, help="Adaptive Brightness level at turn on"
    )
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
