# Custos pour Home Assistant

*English version [below](#custos-for-home-assistant).*

Intégration Home Assistant pour [Custos](https://github.com/eskiiom), le suivi des dépenses de véhicules. Elle crée un appareil par véhicule, avec ses coûts, son énergie et ses échéances.

> **Version 0.1 : lecture seule.** Rien n'est écrit dans Custos. La saisie depuis Home Assistant et le suivi automatique des recharges viendront ensuite (voir [PLAN.md](PLAN.md)).

## Installation

Il faut Home Assistant 2026.10 ou plus récent.

**HACS** : ajoutez ce dépôt comme dépôt personnalisé (catégorie « Intégration »), installez « Custos », puis redémarrez Home Assistant.

**À la main** : copiez `custom_components/custos` dans le dossier `custom_components` de votre configuration, puis redémarrez.

## Configuration

1. Dans Custos, ouvrez Profil → **Assistant IA** et créez un jeton. La portée « lecture seule » suffit.
2. Dans Home Assistant : Paramètres → Appareils et services → Ajouter une intégration → **Custos**.
3. Indiquez l'adresse de Custos, le jeton et, si vous le souhaitez, une adresse de secours. L'adresse principale est essayée en premier à chaque lecture : mettez-y l'adresse locale, et l'adresse publique en secours.
4. Choisissez les véhicules à suivre.

Pour suivre plusieurs comptes Custos, ajoutez l'intégration plusieurs fois. Les véhicules suivis et la fréquence de lecture (30 minutes par défaut) se changent dans les options.

## Entités

| Entité | Contenu |
|---|---|
| Kilométrage | Dernier kilométrage connu de Custos |
| Dépenses du mois | Dépenses saisies depuis le 1er du mois, **sans** assurance, financement ni abonnements |
| Coût total sur 1 mois / 12 mois | Périodes glissantes, assurance, financement et abonnements **compris** |
| Énergie, Entretien, Assurance, Financement, Abonnements | Détail des 12 derniers mois |
| Coût au km, Distance | 12 derniers mois |
| Carburant, Recharge, prix moyens | 12 derniers mois, selon la motorisation |
| Consommation électrique | Hybrides rechargeables, si Custos connaît les km électriques |
| Prochaine échéance, sa date | La plus urgente ; la liste complète est dans l'attribut `schedules` |
| Échéances en retard, proches | Nombre, avec les seuils réglés dans Custos |
| Échéance en retard | Capteur binaire, pour les automatisations |

Les droits de Custos s'appliquent : un véhicule partagé sans les montants n'a pas de capteurs de coût.

### Limites

- Les échéances sont celles créées dans Custos. Le contrôle technique calculé automatiquement, les fins d'assurance ou d'abonnement et les validités ne sont pas fournis par l'API : ils n'apparaissent pas.
- Après un changement de droits de partage, rechargez l'intégration.

## Tableau de bord

Un exemple prêt à adapter se trouve dans [examples/dashboard.yaml](examples/dashboard.yaml).

---

# Custos for Home Assistant

Home Assistant integration for Custos, a vehicle expense tracker. It creates one device per vehicle with its costs, energy and maintenance schedules.

> **Version 0.1 is read-only.** Nothing is written to Custos.

**Requirements:** Home Assistant 2026.10 or later.

**Install:** add this repository to HACS as a custom repository (category "Integration"), install "Custos" and restart. Or copy `custom_components/custos` into your `custom_components` folder.

**Set up:**

1. In Custos, open Profile → **AI assistant** and create a token. The read-only scope is enough.
2. In Home Assistant, go to Settings → Devices & services → Add integration → **Custos**.
3. Enter the address, the token and an optional fallback address. The main address is tried first at each update, so use the local one there.
4. Select the vehicles to follow. Add the integration again for each extra Custos account.

**Good to know:**

- "Expenses this month" covers expenses entered since the 1st and leaves out insurance, financing and subscriptions. "Total cost" sensors use rolling periods and include them.
- Custos sharing rights apply: a vehicle shared without amounts has no cost sensors.
- Only schedules created in Custos are shown. The automatic roadworthiness test, insurance and subscription end dates are not in the API.

## Development

Tests need Linux (or WSL) and Python 3.14:

```bash
curl -fsSLo constraints.txt https://raw.githubusercontent.com/home-assistant/core/2026.10.4/homeassistant/package_constraints.txt
pip install -c constraints.txt pytest-homeassistant-custom-component==0.13.375 ruff
ruff check . && ruff format --check . && pytest
```
