# Architecture et choix techniques

## 1. Analyse des solutions existantes

| Option | Adaptive Lighting ? | Verdict |
|---|---|---|
| **HomeKit Bridge natif de Home Assistant** (`homekit`) | **Non.** Vérifié dans le code source de HA 2026.2.3 : `type_lights.py` n'expose ni `CharacteristicValueTransitionControl` (0x143), ni `SupportedCharacteristicValueTransitionConfiguration` (0x144), ni `CharacteristicValueActiveTransitionCount` (0x24B). Aucune occurrence de « transition » ou « adaptive » dans l'intégration. | Ne peut pas être étendu sans modifier le cœur de HA (exclu par le cahier des charges). |
| **HAP-NodeJS / Homebridge** (`AdaptiveLightingController`) | **Oui.** Implémentation de référence obtenue par rétro-ingénierie, utilisée par des milliers de plugins Homebridge ; l'option apparaît dans Apple Maison. | Excellente référence, mais implique un 2ᵉ runtime (Node.js), un add-on ou un conteneur séparé, une connexion WebSocket/REST vers HA avec un jeton, et deux configurations à maintenir. |
| **Add-on Home Assistant** (Homebridge + plugin HA) | Oui (via HAP-NodeJS). | Ne fonctionne pas sur les installations « Container » / « Core » ; installation non HACS ; dépendance réseau supplémentaire. |
| **HAP-python (pyhap)** | Pas de contrôleur Adaptive Lighting fourni. Mais : la bibliothèque connaît déjà les 3 caractéristiques (`TransitionControl`, `SupportedTransitionConfiguration`, `ActiveTransitionCount`), gère le format `tlv8` et les **réponses d'écriture** (`"r": true`, permission `wr`), indispensables au protocole. C'est la bibliothèque déjà utilisée par l'intégration HomeKit native (HA épingle `HAP-python==5.0.0`). | **Retenue** : aucune dépendance nouvelle, tout tourne dans le processus de HA. Le contrôleur manquant est implémenté ici. |
| **Proxy-alt/hap-bridge** | Oui, portage maison de la logique HAP-NodeJS (`transition.py`). | Même architecture que celle retenue (intégration HA + HAP-python), ce qui la conforte. Projet très jeune (≈ 3 semaines, 0 étoile au 29/11/2026), très large (caméras, HKSV, TV…), écrit en grande partie par une IA. Pas de vérification de parité avec HAP-NodeJS. Non utilisé comme dépendance. |

Limitation de HAP-python à connaître : son décodeur TLV8 concatène les étiquettes répétées et ne sait pas décoder les **listes** (séparateur `0x00 0x00`) utilisées par la courbe de transition. Un décodeur dédié est fourni (`tlv.py`). Autre limite : toute exception dans un `setter` est renvoyée au contrôleur avec le statut `-70402` ; HAP-NodeJS renvoie `-70410` pour certaines requêtes refusées. C'est sans conséquence pratique : dans les deux cas la requête est refusée et l'état en cours conservé.

## 2. Architecture retenue

```
                Apple Maison (iPhone, iPad, Mac)            concentrateur (HomePod / Apple TV)
                         │  HAP sur TCP + mDNS (_hap._tcp), réseau local uniquement
                         ▼
┌──────────────────────── Home Assistant (un seul processus) ─────────────────────────┐
│  custom_components/adaptive_homekit                                                  │
│                                                                                      │
│  bridge.py ── AccessoryDriver HAP-python (port dédié, zeroconf partagé de HA)        │
│     │         Bridge (aid 1) ── LightAccessory × N (aid stables)                     │
│     │                                                                                │
│     ├─ écoute state_changed des lumières exposées  (push, pas de polling)            │
│     ├─ écoute call_service light.turn_on/toggle    (détection des changements manuels)│
│     └─ storage.py : aid / iid / courbes AL / capacités (.storage/)                    │
│                                                                                      │
│  accessory.py ── service Lightbulb : On, Brightness, ColorTemperature, Hue, Sat      │
│     │            + 0x143 / 0x144 / 0x24B si la lampe le permet                        │
│     └─ adaptive_lighting.py : protocole (TLV8), courbe, calcul de température         │
│                                                                                      │
│  light.turn_on / light.turn_off ──► intégrations Hue, Govee, Zigbee, …               │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

* `adaptive_lighting.py` est **indépendant** de Home Assistant et de HAP-python. C'est un portage
  fidèle du `AdaptiveLightingController` de HAP-NodeJS, aligné sur les correctifs récents de sa
  branche principale (horloge en arrière, premier point dans le futur, segments de durée nulle,
  largeur réelle des entiers, courbe d'un seul point refusée, requête malformée ⇒ désactivation).
* `tests/test_hap_nodejs_parity.py` exécute **HAP-NodeJS lui-même** (via Node.js) sur les mêmes
  requêtes et exige des réponses **octet pour octet identiques** et les mêmes températures sur une
  journée simulée complète, pour 6 niveaux de luminosité.

## 3. Le protocole Adaptive Lighting (résumé)

1. Le service `Lightbulb` expose `Brightness` + `ColorTemperature` + les trois caractéristiques de
   transition. C'est ce qui fait apparaître l'option dans les réglages de l'ampoule.
2. `SupportedCharacteristicValueTransitionConfiguration` (lecture) indique les iid de la luminosité
   (type 1) et de la température (type 2).
3. À l'activation, Apple Maison écrit dans `CharacteristicValueTransitionControl` (écriture **avec
   réponse**) une courbe sur ~24 h : points (température en mired, facteur d'ajustement selon la
   luminosité, décalage, durée), plage du multiplicateur de luminosité, intervalle de mise à jour
   (≈ 60 s) et seuil de notification (≈ 10 min). Le concentrateur renouvelle la courbe chaque jour.
4. L'accessoire répond avec l'identifiant de transition et passe `ActiveTransitionCount` à 1.
5. Chaque intervalle : `température = valeur(t) + facteur(t) × clamp(luminosité, min, max)`,
   bornée à la plage de l'ampoule, puis envoyée à la lampe. Les notifications d'événements vers les
   appareils Apple sont limitées au seuil demandé.
6. Une écriture manuelle de `ColorTemperature`, `Hue` ou `Saturation` (ou une requête de
   désactivation, ou la fin de la courbe) désactive la transition (`ActiveTransitionCount` = 0).

## 4. Éviter les boucles et reconnaître les changements manuels

| Source du changement | Détection | Effet |
|---|---|---|
| Apple Maison / Siri / scènes HomeKit | écriture de `ColorTemperature`, `Hue`, `Saturation` | AL désactivé (comme une ampoule native) |
| Home Assistant (UI, automatisations, scripts, scènes, assistants vocaux) | événement `call_service` `light.turn_on`/`toggle` contenant une donnée de couleur (`color_temp_kelvin`, `hs_color`, `rgb_color`, `xy_color`, `effect`, …), cibles résolues (entités, appareils, pièces, étages, libellés, groupes) | AL désactivé |
| Application Hue / Govee, télécommande (état remonté par l'intégration) | `state_changed` : changement de mode couleur, ou température différente de la consigne envoyée (tolérance 3 % / 6 mired), hors fenêtre de grâce de 15 s après nos propres commandes | AL désactivé (option désactivable) |
| Commandes du pont lui-même | `Context` propre à chaque commande + comparaison à la valeur attendue (arrondis mired des ampoules tolérés) | ignoré |
| Luminosité seule (HA ou HomeKit) | — | AL conservé, température recalculée immédiatement |
| Allumage hors HomeKit | transition `off → on` | température adaptative appliquée immédiatement |

Le contexte *parent* n'est volontairement pas considéré comme « interne » : une automatisation
déclenchée par l'une de nos mises à jour et qui change la couleur est bien un changement manuel.

## 5. Fiabilité

* **Identité stable** : aid alloués une fois par entité (clé = identifiant du registre, qui survit
  aux renommages) et iid persistés par (service, caractéristique). Les ajouts de capacités ne
  renumérotent pas le reste ; Apple Maison conserve pièces, noms et automatisations.
* **Redémarrages** : la courbe active est persistée et restaurée (si encore valide) ; les clés
  d'appairage HAP sont dans `.storage/adaptive_homekit.<entry>.hap.json`. Les minuteries des lampes
  restaurées sont décalées (0,5 s par lampe) pour ne pas saturer un pont Hue.
* **Lampe non chargée au démarrage** : l'accessoire est construit à partir des capacités mises en
  cache, donc il ne disparaît pas d'Apple Maison ; il est mis à jour dès que l'entité apparaît.
* **Lampe indisponible** : aucune commande envoyée, AL continue de suivre l'horloge ; à la
  reconnexion, la température courante est appliquée immédiatement.
* **Trafic minimal** : pas de commande si l'écart est < `min_mired_delta` ; pas de commande vers une
  lampe éteinte ; une seule commande (luminosité + température) lors d'un réglage depuis HomeKit.
* **E/S** : aucune lecture/écriture de fichier dans la boucle d'événements (vérifié sur une
  instance réelle : aucun avertissement « Detected blocking call »).
