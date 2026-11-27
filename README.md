# TitouBet

Site perso (non commercial, non référencé) : les paris du jour analysés, la bankroll de chacun synchronisée via Supabase.

- `data/day.json` : Top du jour, combiné fun, F1 (mis à jour chaque jour vers 13 h)
- `data/results.json` : résultats officiels des derniers jours (règlement automatique)
- `data/state.json` : fraîcheur des données par sport
- Scores en direct : tableau public ESPN, lu par le navigateur

Aucune clé secrète dans ce dépôt : seule la clé publique Supabase (publishable) y figure ; les données de chacun sont protégées par RLS.
