# GSIE Spatial dans QGIS

**Version de test** · Aurore dans le navigateur et Atlas dans QGIS partagent le même projet ouvert sur le même poste. QGIS doit rester lancé. L’interface classique demeure accessible dans le menu, avec son propre historique.

## Installer et lancer

1. Dans GitHub Actions, ouvrez le dernier résultat CI de la branche testée et téléchargez **QGISIA2-plugin**. Décompressez l’archive de téléchargement une seule fois. Elle contient `QGISIA2.zip` et son empreinte SHA-256.
2. Dans un profil QGIS de test, ouvrez **Extensions → Installer/Gérer les extensions → Installer depuis un ZIP**. Sélectionnez le fichier intérieur `QGISIA2.zip`. Activez **QGISIA2**. Si vous avez remplacé une version précédente, redémarrez QGIS.
3. Chargez votre projet et utilisez **Ctrl + Maj + G** pour Atlas. Pour Aurore, cliquez sur **Aurore** dans le panneau ou choisissez **Extensions → GSIE Spatial → Aurore · Navigateur**. Utilisez toujours les liens générés par l’extension.
4. Si QtWebEngine manque ou ne peut pas charger l’interface, Atlas bascule sur les widgets Qt natifs. Le bouton **Modèle dans Aurore** ouvre les réglages dans le navigateur. Les deux vues partagent la sélection.

## Premier essai gratuit

Commencez sur une copie d’un projet avec deux couches vectorielles en Lambert-93. Donnez-leur des noms distincts, par exemple `Parcelles 2025` et `Parcelles 2026`, avec un champ commun `ref` unique, non nul et stable.

| Dans quelle vue | Action | Vérification |
|---|---|---|
| Aurore | Saisissez « Liste les couches » puis cliquez sur **Atlas** sans envoyer. | Le brouillon arrive dans le panneau. |
| Atlas | Appuyez sur Entrée. | L’inventaire apparaît dans les deux vues. |
| Aurore | Demandez « Compare Parcelles 2025 et Parcelles 2026 ». | L’assistant propose le champ commun. |
| Atlas | Choisissez **ref** et confirmez. | La comparaison distingue ajouts, suppressions et modifications. |
| Aurore | Demandez « Prépare le bilan de livraison de Parcelles 2025 vers Parcelles 2026 par ref ». | Consultez et téléchargez le bilan Markdown. Rechargez la page pour vérifier l’historique. |
| Atlas | Envoyez « Crée un tampon de 25 m autour de Parcelles 2026 ». | Vérifiez la couche temporaire sur la carte. Exportez-la pour la conserver. |

Les outils QGIS intégrés traitent ces commandes sans modèle. Si le projet diffère, adaptez les noms. Une demande de précision expire après cinq minutes. En cas de conflit entre deux saisies simultanées, récupérez votre texte avec le bouton prévu. Si la liaison est interrompue, contrôlez la carte et la conversation avant de renvoyer une commande.

## Choisir une IA pour les questions libres

- **Ollama**. Démarrez le service local sur `127.0.0.1:11434` avec un modèle déjà installé. Dans **Configurer l’IA → Ollama**, choisissez le modèle, vérifiez-le et essayez « Explique ce qu’est une projection cartographique ». Un modèle sans prise en charge des outils reste en discussion seule.
- **API**. Sélectionnez OpenAI, Google Gemini, NVIDIA NIM ou OpenRouter. Confirmez le modèle accessible sur votre compte. Saisissez la clé uniquement dans le champ dédié et lisez l’accord de traitement distant. La vérification du catalogue ne mesure ni les crédits disponibles ni le coût de la prochaine question. Une demande peut déclencher plusieurs appels facturés.

Les commandes reconnues passent d’abord par QGIS. Pour le reste, le modèle peut obtenir la liste des couches, leurs références et champs, des diagnostics et des statistiques agrégées. Il peut demander une précision. Il ne dispose pas d’un outil pour exécuter des scripts ou modifier les couches. La création du tampon relève du moteur local. Contrôlez les conclusions du modèle et les données de sortie avant utilisation.

## Durée de la session et données

- Les messages, le brouillon, le modèle choisi et la clé éventuelle sont gérés en mémoire par l’extension. Les discussions sont limitées à 12 par session et 64 tours par discussion, sous réserve de la taille des résultats. Une discussion inactive expire après 12 heures. La session est réinitialisée quand le projet est vidé, que l’extension est arrêtée ou que QGIS se ferme.
- En mode API, les prochaines demandes, le contexte récent depuis le dernier choix de moteur et les résultats des outils peuvent être envoyés au fournisseur. Les noms de couches et de champs peuvent être sensibles. Utilisez uniquement des projets autorisés pour cet usage. Revenir aux outils QGIS retire la clé de la configuration active. Un appel déjà transmis ne peut pas être rappelé.
- Le changement de moteur laisse l’historique visible et ouvre un nouveau contexte pour l’IA. Une discussion très longue reste visible au-delà de la portion envoyée au modèle. Télécharger les bilans à conserver.

## Reproduire les essais

Depuis la racine du dépôt, après installation des dépendances de test dans un environnement isolé, lancez `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python scripts/run_offline_tests.py`. Les scripts suivants nécessitent une installation PyQGIS avec Processing. Lancez-les hors de la console QGIS, dans un environnement de test séparé.

```bash
export QT_QPA_PLATFORM=offscreen
export PYTHONPATH="$PWD:/usr/share/qgis/python/plugins"
export GSIE_BROWSER_PYTHON="/chemin/vers/venv-playwright/bin/python"
export GSIE_CHROMIUM="$(command -v google-chrome)"
/usr/bin/python3 scripts/smoke_spatial_dock.py
/usr/bin/python3 scripts/smoke_spatial_ollama.py
/usr/bin/python3 scripts/smoke_spatial_clients.py
```

Le deuxième script simule le transport Ollama pour contrôler les erreurs et la reprise d’une clarification. Le troisième pilote un vrai Chrome et un panneau Qt natif avec des données synthétiques. Pour y ajouter une inférence réelle, définissez `GSIE_TEST_OLLAMA` sur le nom exact d’un modèle local installé. Une exécution CI sur push dont le message de commit contient `[test-ollama]` demande aussi ce test avec un conteneur temporaire. Ce test contrôle le transport et la réception du texte dans les deux vues. Il ne mesure pas la qualité du raisonnement SIG du modèle.

