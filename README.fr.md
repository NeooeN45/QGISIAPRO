# GSIE Spatial

**Intelligence géospatiale et automatisation pour QGIS et l'écosystème Quintessences.**

[English](README.md) · [Documentation](docs/README.md) · [Intégration GSIE](GSIE_INTEGRATION.md)

GSIE Spatial est le nouveau nom produit de QGISIAPRO (anciennement présenté sous le nom GeoSylva AI). Il ne s'agit pas de l'application forestière GeoSylva. C'est la brique SIG généraliste de Quintessences (Horizon Origin).

## Fonctionnalités actuelles

- Assistant conversationnel et outils de traitement dans QGIS.
- Routage de modèles IA selon la configuration et le fournisseur disponible.
- Gestion de couches, styles, reprojections, indices spectraux, analyses raster et export de cartes.
- Connecteurs géographiques (géocodage, météo, imagerie satellite/STAC, sources publiques françaises).
- Bridge local authentifié et serveur MCP lié à l'environnement QGIS.

Le plugin conserve le nom technique `QGISIA2`, les réglages existants et les identifiants d'outils. Certaines fonctions requièrent QGIS, des données ou un accès réseau. Les fonctionnalités futures du moteur Rust et du MCP autonome ne sont pas assimilées à une version publiée.

## Démarrer

Installer une archive de version vérifiée depuis le gestionnaire d'extensions QGIS. Pour le développement :

```bash
git clone https://github.com/NeooeN45/QGISIAPRO.git
cd QGISIAPRO
npm ci
npm run dev
npm run lint
npm run test
npm run build
```

Le serveur de développement UI seul ne fournit pas les capacités QGIS. Voir le [guide d'installation](docs/guides/PLUGIN_INSTALLATION.md), le [guide MCP](docs/architecture/MCP_SERVER.md) et les [instructions de contribution](CONTRIBUTING.md). Les tests utilisant QGIS réel ou des modèles API ne doivent être lancés qu'avec les prérequis, autorisations et budgets appropriés.

Le bridge ne doit jamais être exposé directement sur Internet. La licence MIT existante est conservée.

## Refonte

Consulter le [plan de migration](docs/product/GSIE_SPATIAL_MIGRATION.md) et [l'issue de suivi](https://github.com/NeooeN45/QGISIAPRO/issues/2). Les versions publiées et résultats de tests seront distingués des prototypes.
