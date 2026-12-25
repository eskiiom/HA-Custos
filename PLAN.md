# Plan

Deux objectifs : afficher un récapitulatif de Custos dans Home Assistant, et envoyer à Custos des données que Home Assistant connaît (recharges, kilométrage).

| Étape | Contenu | Custos |
|---|---|---|
| v0.1 (faite) | Connexion, capteurs par véhicule, exemple de tableau de bord | Inchangé |
| v0.2 (faite) | Actions : ajouter une dépense, mettre à jour le kilométrage, marquer une échéance faite. Réception des webhooks signés | Inchangé |
| **v0.3** | Suivi des recharges à domicile et envoi à Custos | Inchangé |
| Lot Custos | Voir plus bas | **Accord requis avant développement** |
| v1.0 | Documentation complète et publication | |

## Recharges à domicile (v0.3)

- **Par défaut : une seule dépense « Recharge » par mois et par véhicule**, pour ne pas encombrer Custos. Au choix aussi : par semaine ou par recharge. Le détail reste dans Home Assistant.
- Source de consommation : n'importe quelle entité d'énergie (kWh), choisie par véhicule.
- Tarif : prix fixe, heures pleines / heures creuses avec leurs plages, ou entité de prix.
- Envoi automatique ou après validation.
- Le mois d'activation ne doit pas compter deux fois les recharges déjà saisies à la main.
- Une recharge à cheval sur deux mois est répartie selon les kWh de chaque mois.
- `POST /expenses` n'enregistre le détail de la recharge que si `energieKwh` et `prixParKwh` sont tous deux fournis ; `typeBorne` vaut `publique` par défaut, il faut envoyer `domicile`.

## Kilométrage

- Action manuelle ou automatisation depuis la v0.2 ; suivi automatique d'un capteur à prévoir.
- L'API accepte une valeur plus basse que l'actuelle : le module la refuse (v0.2).
- Une mise à jour par jour au plus, chacune étant inscrite au journal de Custos.

## Lot Custos (à valider)

- Route de synthèse : coût du mois civil, échéances calculées (contrôle technique, assurance et abonnements compris).
- Identifiant anti-doublon à la création d'une dépense : déjà ajouté par Custos le 25/12/2026. Le module n'en dépend pas : il cherche la dépense avant de la renvoyer.
- Modification d'une dépense par l'API, pour tenir à jour la ligne mensuelle après chaque recharge.
- Création du webhook par le jeton, sans copie manuelle.
