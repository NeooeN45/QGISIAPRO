# GSIE Spatial · Contrôles locaux dans QGIS

Le serveur de l’extension accepte des demandes ciblées sur le projet ouvert. Les cinq parcours ci-dessous sont déterministes, sans modèle ni clé. Les fournisseurs de données QGIS peuvent eux-mêmes consulter des ressources distantes si la couche provient d’un service en ligne.

## Démarrage

Depuis un projet de test, envoyer une requête authentifiée au point d’entrée existant `POST /api/llm/agent`. Utiliser le client intégré et le jeton du bridge local. Ne jamais copier le jeton dans un rapport ou dans une URL.

```json
{
  "query": "Prépare le bilan de livraison de Parcelles 2025 vers Parcelles 2026 par ref",
  "local_only": true,
  "stream": false
}
```

| Demande | Effet attendu |
|---|---|
| Liste les couches | Nombre total et noms des 50 premières couches |
| Contrôle Parcelles 2026 | État du SCR, géométries, attributs et étendue du contrôle |
| Compare Parcelles 2025 et Parcelles 2026 par ref | Ajouts, suppressions, écarts de géométrie, d’attributs et de schéma |
| Prépare le bilan de livraison de Parcelles 2025 vers Parcelles 2026 par ref | Comparaison puis diagnostic de la nouvelle couche et note Markdown à partir des compteurs |
| Crée un tampon de 25 m autour de Parcelles 2026 | Une nouvelle couche temporaire, avec contrôle du résultat et des attributs |

Les deux couches doivent être distinctes, dans le même SCR valide. La clé métier doit être renseignée, unique, de type texte ou entier et stable entre versions. Avec deux GeoPackage, la colonne fid est exclue des attributs si elle est la clé primaire technique des deux sources et qu’une autre clé a été choisie. Utiliser fid comme clé de rapprochement déclenche une revue. Une modification de clé apparaît comme un retrait et un ajout. Toute comparaison des géométries porte sur le WKB exact. Un changement d’ordre des sommets ou de précision peut donc créer un écart.

La comparaison est bornée à 10 000 entités et 128 champs par couche et 32 Mio cumulés de contenu encodé. Les contrôles de validité sur la nouvelle version portent sur les 1 500 premières entités au plus. Une lecture incomplète doit rester visible. Pas de certification topologique ou métier. Le tampon est planaire, sur couche projetée en mètres, sans reprojection implicite. Les résultats temporaires doivent être enregistrés séparément pour les conserver. Pour de gros traitements interactifs, mesurer le temps de blocage sur la machine cible, les opérations PyQGIS s’exécutent sur le thread QGIS.

## Contrat pour le futur client

- `GET /api/llm/health` expose `local_agent` indépendamment de `vendor_ready`.
- `local_only: true` empêche le recours à un modèle sur cette route, y compris si la demande n’est pas comprise. Sans ce paramètre, les demandes non reconnues suivent la configuration habituelle du modèle.
- Pour `stream: false`, lire `result.status`, pas seulement le code HTTP. `completed` indique l’exécution des contrôles demandés. `review` ou `partial` appellent une vérification. `failed` indique un échec. `needs_input` réclame une demande plus précise.
- En cas de `paused`, afficher `question` et les choix `options`. Renvoyer `session_id` et `selected_option` à `POST /api/llm/agent/respond`. Utiliser le libellé exact proposé. La pause expire après cinq minutes et ne peut être consommée qu’une fois.
- En flux SSE, exploiter `ask_user` et `final`, puis le marqueur `[DONE]`. Le résultat local inclut `engine`, `model_calls`, `evidence` si disponible et `report_markdown` pour le bilan. Les libellés de couches restent des données à afficher en texte.
- Le serveur MCP en mode bridge expose `getLayerReferences` et `compareLayerVersions`. Le profil MCP headless sans QGIS garde son périmètre initial.
- Le suivi des coûts de modèle est en mémoire, par instance. Il distingue estimation, tarif connu et coût inconnu. Un plafond vérifié après un envoi ne garantit pas la dépense finale en cas d’appels simultanés ou de prix indisponible.

## Reproduire les essais

```bash
python -m pip install -r requirements-ci.txt
python scripts/run_offline_tests.py
python evals/gsie_spatial/run.py run --mode intent-baseline --fail-under 1
```

Pour le test PyQGIS, utiliser un interpréteur dédié avec QGIS et Processing déjà installés. Exemple Linux, en dehors de la console d’un projet ouvert.

```bash
QT_QPA_PLATFORM=offscreen PYTHONPATH=/usr/share/qgis/python/plugins /usr/bin/python3 scripts/smoke_local_qgis.py
```

Le test démarre un serveur local temporaire et passe par le bridge HTTP avec des couches synthétiques. Il vérifie les compteurs, le refus d’une clé absente ou répétée, les coordonnées en degrés, les homonymes, le flux SSE, la reprise, le plafond d’échantillonnage et la surface approximative des tampons. Il ne valide ni le navigateur, ni les services IA distants, ni les installateurs Windows ou macOS.

## Mesure de charge reproductible

Lancer `scripts/benchmark_local_delivery.py` dans le même environnement PyQGIS pour rejouer cinq essais par taille. La mesure commence après la création des couches et couvre l’appel direct au service, le rapprochement, le contrôle de la nouvelle version et le rendu Markdown. Chaque couche contient des carrés à quatre sommets, une clé entière et un champ texte. Une valeur sur dix est modifiée. Les fichiers, le réseau, le navigateur, le démarrage de QGIS et les temps de saisie sont exclus.

Sur l’environnement Linux de développement, QGIS 3.40.6, les médianes observées sont de 1,49 ms pour 100 entités par couche, 12,19 ms pour 1 000 et 104,4 ms pour 10 000. Dans ce dernier cas, les 1 000 changements sont retrouvés mais la revue est requise car le contrôle de validité se limite à 1 500 objets. À 10 001 entités par couche, le traitement refuse explicitement la comparaison. Les fichiers clients, les géométries complexes et les autres postes peuvent avoir des performances différentes.
