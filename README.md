# Adaptive HomeKit Bridge pour Home Assistant

Intégration personnalisée Home Assistant (installable via HACS) qui expose vos éclairages Home
Assistant dans **Apple Maison** comme de vrais accessoires HomeKit, avec prise en charge complète
de l'**Éclairage adaptatif** (*Adaptive Lighting*). L'intégration HomeKit Bridge native de Home
Assistant ne l'implémente pas.

Elle fonctionne avec toute entité `light` disposant de la luminosité et de la température de
couleur, quel que soit le fabricant : Philips Hue (White Ambiance, White and Color Ambiance,
rubans), Govee, Zigbee2MQTT, ZHA, deCONZ, etc.

* 100 % local : HAP (HomeKit Accessory Protocol) sur votre réseau, aucun cloud Hue ou Govee.
* Aucune dépendance supplémentaire : utilise HAP-python, déjà utilisé par HomeKit natif.
* Événements Home Assistant (push), pas de polling.

> **Ce qui a été vérifié et ce qui ne l'a pas été** : voir [Statut de vérification](#statut-de-vérification).

---

## Prérequis

| | |
|---|---|
| Home Assistant | 2025.6 ou plus récent (testé sur **2026.2.3**, Python 3.13) |
| Apple | iOS / iPadOS 14 ou plus récent |
| **Concentrateur domestique** | **HomePod, HomePod mini ou Apple TV**, obligatoire pour l'Éclairage adaptatif (exigence d'Apple, valable aussi pour les ampoules natives) |
| Réseau | HA et les appareils Apple sur le même réseau local, mDNS (Bonjour) autorisé |

## Installation

### Via HACS (recommandé)

1. HACS → menu ⋮ → **Dépôts personnalisés** → ajouter `https://github.com/Springwip/homebridge`,
   catégorie **Intégration**.
2. Rechercher **Adaptive HomeKit Bridge** → **Télécharger**.
3. Redémarrer Home Assistant.

### Manuellement

Copier `custom_components/adaptive_homekit` dans le dossier `config/custom_components/` de Home
Assistant, puis redémarrer.

## Configuration

1. **Paramètres → Appareils et services → Ajouter une intégration → Adaptive HomeKit Bridge**.
2. Choisir un nom de pont et un port TCP (par défaut `21080`, distinct de la plage du pont natif
   qui commence à `21063`).
3. Sélectionner les éclairages à exposer (149 au maximum par pont ; vous pouvez créer plusieurs
   ponts).
4. Une notification affiche le **QR code** et le **code de configuration**. Dans Apple Maison :
   **+ → Ajouter un accessoire** → scanner le code.
5. Dans Apple Maison, ouvrir les réglages d'une ampoule : l'option **Éclairage adaptatif**
   apparaît pour les lampes compatibles. L'activer.

### Options (Paramètres → Appareils et services → Adaptive HomeKit Bridge → Configurer)

* **État et compatibilité** : état du pont, appairage, code de configuration, et pour chaque lampe
  ses capacités et sa compatibilité avec l'Éclairage adaptatif. Les lampes exposées en double par
  le HomeKit Bridge natif y sont signalées.
* **Choisir les éclairages**.
* **Réglages d'un éclairage** :
  * activer ou désactiver l'Éclairage adaptatif pour cette lampe ;
  * **émulation RVB** pour les lampes sans canal blanc (ex. Govee RGB) : la température est
    convertie en teinte/saturation ;
  * températures **la plus chaude / la plus froide** autorisées (par ex. limiter une lampe à
    2700–5000 K) ;
  * **décalage** de la température adaptative (en mired, positif = plus chaud).
* **Réglages du pont** : activer ou désactiver le pont, durée de transition des mises à jour (pour
  les lampes qui gèrent les transitions), écart minimal avant d'envoyer une commande, détection des
  changements faits hors HomeKit, adresse IP annoncée (Docker, plusieurs réseaux).

### Entités créées (appareil « pont »)

| Entité | Rôle |
|---|---|
| `sensor.<pont>_status` | `running`, `waiting_for_pairing`, `stopped`, `disabled` ; liste des lampes exposées ou manquantes |
| `binary_sensor.<pont>_paired_with_apple_home` | appairé ou non (code de configuration en attribut tant que non appairé) |
| `sensor.<pont>_connected_apple_devices` | connexions HomeKit ouvertes |
| `sensor.<pont>_lights_with_adaptive_lighting` | nombre de lampes en mode adaptatif |
| `binary_sensor.<pont>_<lampe>_adaptive_lighting` | Éclairage adaptatif actif ; attributs : compatibilité, raison si incompatible, plage K, température cible actuelle, début/fin de la courbe, raison de la dernière désactivation |
| `switch.<pont>_bridge` | activer ou désactiver le pont |
| `button.<pont>_reset_homekit_pairing` | réinitialiser l'appairage (désactivé par défaut) |

Services : `adaptive_homekit.disable_adaptive_lighting` (entités `light`) et
`adaptive_homekit.reset_pairing` (pont).

## Compatibilité matérielle

| Éclairage | Capacités HA | Éclairage adaptatif |
|---|---|---|
| Hue White Ambiance | luminosité + `color_temp` | ✅ natif |
| Hue White and Color Ambiance, rubans Hue | `color_temp` + `xy` | ✅ natif (teinte/saturation synchronisées) |
| Govee avec blanc réglable | `color_temp` + `rgb` | ✅ natif (plage de l'appareil, ex. 2000–9000 K) |
| Govee RGB / RGBIC sans blanc | `rgb` / `hs` | ⚙️ uniquement avec l'**émulation RVB** activée (rendu approximatif) |
| Variateur seul | `brightness` | ❌ (pas de température de couleur) |
| Prise / on-off | `onoff` | ❌ |

La détection est automatique (`supported_color_modes`, plage `min/max_color_temp_kelvin`, prise en
charge des transitions). L'option n'est **jamais** proposée à Apple Maison pour une lampe qui n'en a
pas les capacités.

## Fonctionnement

* Apple Maison envoie une courbe de 24 h, que le concentrateur renouvelle chaque jour. Toutes les
  ~60 s, le pont calcule la température pour l'heure et la luminosité courantes et l'applique via
  `light.turn_on` (`color_temp_kelvin`). La luminosité est prise en compte comme sur une ampoule
  native : plus la lampe est lumineuse, plus la lumière est froide.
* Pas de commande si la lampe est éteinte ou si la valeur ne change pas assez. La température est
  appliquée dès l'allumage, dans la même commande si l'allumage vient de HomeKit.
* **Désactivation automatique** si la couleur ou la température est modifiée manuellement :
  * depuis Apple Maison ou Siri ;
  * depuis Home Assistant (interface, automatisation, script, scène, assistant vocal) : tout
    `light.turn_on` portant une couleur, quelle que soit la cible (entité, pièce, appareil…) ;
  * depuis l'application Hue ou Govee ou une télécommande, si l'intégration remonte le changement
    (option désactivable).

  Un changement de **luminosité seule** ne désactive pas l'Éclairage adaptatif : la température est
  recalculée. Les mises à jour faites par le pont ne sont jamais prises pour des changements
  manuels.
* L'état est conservé après un redémarrage de Home Assistant (courbe, identifiants, appairage).

Détails techniques : [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Cohabitation avec le HomeKit Bridge natif

Les deux intégrations peuvent fonctionner en même temps (ports et noms mDNS distincts). En
revanche, **n'exposez pas la même lampe dans les deux**, sinon elle apparaîtra en double dans Apple
Maison. Excluez les lampes concernées du filtre du pont natif. L'écran « État et compatibilité »
signale les doublons probables.

## Limitations connues

* **Concentrateur obligatoire** : sans HomePod ni Apple TV, Apple Maison n'affiche pas l'option.
  C'est une règle d'Apple, pas une limite du pont.
* **Protocole non publié** : Apple ne documente pas cette partie de HAP. L'implémentation reproduit
  à l'identique celle de HAP-NodeJS (Homebridge), obtenue par rétro-ingénierie. Une future version
  d'iOS pourrait la changer. Ce risque est le même pour Homebridge.
* **Allumage hors HomeKit** : quand une lampe est allumée depuis HA ou l'application du fabricant,
  elle peut afficher sa dernière température pendant environ 1 s avant la correction. Allumée
  depuis HomeKit, la bonne température est envoyée dans la même commande.
* **Changements faits hors HA** (application Hue/Govee) : détectables seulement si l'intégration de
  la lampe remonte l'état. Pour certaines intégrations Govee sur le cloud, la remontée peut être
  lente ou absente.
* **Émulation RVB** : approximation du blanc par des LED de couleur, le rendu dépend de l'appareil.
* La mise à jour du pont (ajout ou retrait de lampes, options) redémarre le serveur HAP pendant
  quelques secondes.

## Dépannage

* **L'option Éclairage adaptatif n'apparaît pas** : vérifier le concentrateur (Maison → Réglages de
  la maison → Concentrateurs) ; vérifier que l'attribut `compatibility` du capteur
  `…_adaptive_lighting` vaut `native` ou `emulated` ; fermer puis rouvrir Apple Maison.
* **Le pont n'est pas trouvé** : mDNS bloqué (VLAN, pare-feu) ou Docker sans `network_mode: host` ;
  renseigner « adresse IP annoncée ».
* **Diagnostics** : Paramètres → Appareils et services → Adaptive HomeKit Bridge → ⋮ →
  *Télécharger les diagnostics* (sans clés ni code de configuration). Journal détaillé :

  ```yaml
  logger:
    logs:
      custom_components.adaptive_homekit: debug
  ```

## Statut de vérification

Vérifié automatiquement (voir `tests/`) :

| Vérification | Résultat |
|---|---|
| Parité octet pour octet avec **HAP-NodeJS 0.14.3** (réponses d'écriture, de lecture, configuration supportée, températures sur 22 h × 6 luminosités) | ✅ identique |
| 93 tests (protocole, TLV8, capacités, intégration HA : transitions, luminosité, changements manuels par chaque source, redémarrages, courbe expirée, lampe absente ou indisponible, échec de service, notifications limitées, 60 lampes, interface de configuration) | ✅ |
| **Bout en bout réel** (`tests/e2e/run_e2e.sh`) : vrai Home Assistant 2026.2.3 + vrais `LightEntity` simulant Hue/Govee, appairage par un **vrai contrôleur HomeKit** (`aiohomekit`, celui de l'intégration HomeKit Controller de HA) en TCP avec le code du QR ; base d'accessoires conforme ; activation de l'Éclairage adaptatif exactement comme Apple Maison (écriture avec réponse) ; commandes de température envoyées aux lampes ; état restauré après redémarrage de HA ; désactivation par écriture manuelle ; aucune E/S bloquante | ✅ |
| Annonce mDNS `_hap._tcp` (catégorie pont, statut appairé) | ✅ |

**Non vérifié** : l'affichage de l'option dans l'application Apple Maison sur un iPhone réel avec
un concentrateur. Ce test demande du matériel Apple, indisponible dans l'environnement de
développement. Le pont expose les mêmes caractéristiques et produit les mêmes réponses que
HAP-NodeJS, dont on sait qu'il fait apparaître l'option sur les accessoires Homebridge, mais le
critère final reste à confirmer sur votre installation :

1. ajouter le pont dans Apple Maison ;
2. ouvrir les réglages d'une lampe Hue White Ambiance : l'option **Éclairage adaptatif** doit être
   présente ;
3. l'activer : `binary_sensor.<pont>_<lampe>_adaptive_lighting` passe à `on` et la lampe change de
   température au fil de la journée.

Merci d'ouvrir un ticket avec les diagnostics si ce n'est pas le cas.

## Développement

```bash
python3.13 -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
pytest                                    # tests unitaires et d'intégration
(cd tests/hap_nodejs_harness && npm install) && pytest tests/test_hap_nodejs_parity.py
# bout en bout (HA réel + contrôleur HomeKit réel) :
python3.13 -m venv /tmp/ctrl && /tmp/ctrl/bin/pip install aiohomekit
tests/e2e/run_e2e.sh .venv/bin/python /tmp/ctrl/bin/python
```

Structure :

```
custom_components/adaptive_homekit/
  adaptive_lighting.py  protocole Adaptive Lighting (indépendant de HA)
  tlv.py                TLV8 avec listes
  accessory.py          accessoire Lightbulb ⇄ entité light, boucle adaptative, détection manuelle
  bridge.py             serveur HAP, appairage, événements HA
  capabilities.py       détection des capacités
  storage.py            aid/iid stables, courbes, cache
  config_flow.py        interface de configuration
  sensor.py binary_sensor.py switch.py button.py diagnostics.py
tests/                  pytest + parité HAP-NodeJS + bout en bout
```

Le dossier `custom_components/` est indépendant des fichiers historiques du dépôt (`install`,
`configuration.yaml`), qui ne sont pas modifiés.
