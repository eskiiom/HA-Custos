# Custos pour Home Assistant

*English version [below](#custos-for-home-assistant).*

Intégration Home Assistant pour [Custos](https://github.com/eskiiom), le suivi des dépenses de véhicules. Elle crée un appareil par véhicule, avec ses coûts, son énergie et ses échéances.

Elle permet aussi de saisir dans Custos (dépense, kilométrage, échéance faite) et de réagir aussitôt à ce qui s'y passe. Le suivi automatique des recharges viendra ensuite (voir [PLAN.md](PLAN.md)).

## Installation

Il faut Home Assistant 2026.10 ou plus récent.

**HACS** : ajoutez ce dépôt comme dépôt personnalisé (catégorie « Intégration »), installez « Custos », puis redémarrez Home Assistant.

**À la main** : copiez `custom_components/custos` dans le dossier `custom_components` de votre configuration, puis redémarrez.

## Configuration

1. Dans Custos, ouvrez Profil → **Connexions** → **Jetons d'accès** et créez un jeton. La portée « lecture seule » suffit pour consulter ; prenez « lecture + saisie » pour utiliser les actions.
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

## Actions

Rien n'est écrit dans Custos sans l'appel d'une de ces actions, sauf si vous activez le suivi des recharges.

| Action | Effet |
|---|---|
| `custos.add_expense` | Ajoute une dépense. Avec un volume ou une énergie, le prix unitaire (ou le montant) manquant est calculé |
| `custos.update_mileage` | Met à jour le kilométrage. Une valeur plus basse est refusée, sauf avec `allow_lower` |
| `custos.mark_schedule_done` | Marque une échéance comme faite, d'après son nom ou son identifiant |

```yaml
action: custos.add_expense
data:
  device_id: VOTRE_VEHICULE
  category: recharge
  energy: 9.4
  price_per_kwh: 0.1812
```

Si Custos ne confirme pas une saisie, l'action échoue et n'est pas renvoyée : vérifiez dans Custos avant de recommencer, pour éviter un doublon.

## Recharges à domicile (facultatif)

Le module mesure l'énergie d'une prise ou d'une borne et l'enregistre dans Custos : par défaut, **une seule dépense « Recharge » par mois et par véhicule**.

Dans les options de l'intégration, ouvrez **Recharges à domicile** et choisissez :

- **le compteur** : une entité d'énergie (kWh, Wh…) qui ne mesure que la recharge de ce véhicule ;
- **le regroupement** : par mois, par semaine ou par recharge ;
- **l'envoi** : après validation (par défaut) ou automatique ;
- **le tarif** : prix fixe, heures pleines / heures creuses, ou entité de prix.

Avec la validation, une demande apparaît dans Paramètres → Réparations à la fin de chaque période. Le bouton **Envoyer les recharges** de l'appareil fait la même chose, par exemple depuis un tableau de bord.

À savoir :

- Seule la consommation postérieure à l'activation est comptée. **Ne saisissez plus ces recharges à la main**, elles compteraient deux fois.
- L'énergie est chiffrée au moment où le compteur change : pour les heures creuses, prenez un compteur qui se met à jour souvent.
- Si Custos est injoignable, l'envoi reprend tout seul. Si une réponse se perd, le module cherche la dépense dans Custos, d'après sa note, avant de la renvoyer.
- Une période de moins de 0,5 kWh (veille de la borne) est reportée sur la suivante. Un saut de compteur impossible (plus de 25 kW en moyenne) est ignoré et signalé dans le journal.

## Événements en temps réel (facultatif)

1. Ouvrez les options de l'intégration et copiez l'une des adresses affichées.
2. Dans Custos, ouvrez Profil → **Connexions** → **Webhooks**, créez un webhook avec cette adresse et choisissez les événements.
3. Collez le secret affiché par Custos dans les options de l'intégration.

Chaque véhicule reçoit une entité **Activité** : dépense ajoutée, kilométrage mis à jour, échéance proche ou en retard. Les capteurs sont relus à chaque événement. Les envois mal signés ou vieux de plus de cinq minutes sont refusés.

## Tableau de bord

Un exemple prêt à adapter se trouve dans [examples/dashboard.yaml](examples/dashboard.yaml).

---

# Custos for Home Assistant

Home Assistant integration for Custos, a vehicle expense tracker. It creates one device per vehicle with its costs, energy and maintenance schedules.

It can also record data in Custos and react to its events.

**Requirements:** Home Assistant 2026.10 or later.

**Install:** add this repository to HACS as a custom repository (category "Integration"), install "Custos" and restart. Or copy `custom_components/custos` into your `custom_components` folder.

**Set up:**

1. In Custos, open Profile → **Connections** → **Access tokens** and create a token. The read-only scope is enough to view data; use the read and write scope for the actions.
2. In Home Assistant, go to Settings → Devices & services → Add integration → **Custos**.
3. Enter the address, the token and an optional fallback address. The main address is tried first at each update, so use the local one there.
4. Select the vehicles to follow. Add the integration again for each extra Custos account.

**Actions:** `custos.add_expense`, `custos.update_mileage` (refuses a lower value unless `allow_lower` is set) and `custos.mark_schedule_done`. Nothing is written to Custos unless you call one of them or turn on home charging. If Custos does not confirm an entry, the action fails and is not sent again: check in Custos first, to avoid a duplicate.

**Home charging (optional):** in the integration options, open **Home charging** and pick the energy meter of the plug or wall box. By default the module records one "Charging" expense per month and per vehicle; per week or per charge is also possible. The rate can be fixed, peak / off-peak or read from an entity. Expenses are sent after your review in Settings → Repairs, or automatically. Only consumption after activation is counted, so stop entering these charges by hand. If an answer from Custos is lost, the module looks for the expense there before sending it again.

**Real-time events (optional):** open the integration options and copy one of the addresses shown. In Custos, go to Profile → **Connections** → **Webhooks**, create a webhook with it, then paste its secret into the options. Each vehicle gets an **Activity** event entity, and sensors are refreshed on every event.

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
