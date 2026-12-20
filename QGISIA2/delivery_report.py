"""Portable delivery note. Only aggregate counts and fixed labels leave this renderer."""
from __future__ import annotations


def delivery_note(report: dict) -> str:
    """Render a shareable Markdown note, keeping names, values and IDs out."""
    counts, schema, audit = report["counts"], report["schema"], report["audit"]

    def number(n):
        if type(n) is not int or n < 0:
            raise ValueError("Invalid count")
        return str(n)

    rows = (
        ("Entités avant", counts["before"]), ("Entités après", counts["after"]),
        ("Ajouts", counts["added"]), ("Suppressions", counts["removed"]),
        ("Géométrie seule modifiée", counts["geometry_only"]),
        ("Attributs seuls modifiés", counts["properties_only"]),
        ("Géométrie et attributs modifiés", counts["geometry_and_properties"]),
        ("Inchangées sur les éléments comparés", counts["unchanged"]),
        ("Champs communs hors clé", schema["compared"]), ("Champs ajoutés", schema["added"]),
        ("Champs retirés", schema["removed"]), ("Types modifiés", schema["type_changed"]),
        ("Entités contrôlées dans la nouvelle version", audit["inspected"]),
        ("Géométries invalides", audit["invalid"]), ("Géométries vides", audit["empty"]),
        ("Géométries non vérifiées parmi les entités lues", audit["unchecked"]),
        ("Champs avec des valeurs manquantes", audit["fields_with_gaps"]),
    )
    lines = ["# GSIE Spatial · Bilan de livraison", "",
             "**À vérifier avant transmission**" if report["status"] == "review"
             else "**Contrôles exécutés**", "", "| Indicateur | Nombre |", "|---|---:|"]
    lines.extend(f"| {label} | {number(value)} |" for label, value in rows)
    checks = [
        (counts["removed"], "Confirmer les suppressions auprès du producteur."),
        (counts["added"] and counts["removed"], "Vérifier la stabilité de la clé entre les versions."),
        ("technical_key" in report["review_reasons"], "Une clé technique peut être renumérotée lors d’un export."),
        ("schema_changed" in report["review_reasons"], "Revoir le schéma avec le destinataire."),
        ("active_filter" in report["review_reasons"], "Un filtre restreint les données comparées."),
        ("edit_session" in report["review_reasons"], "Une couche est en cours de modification."),
        ("missing_geometry" in report["review_reasons"], "Des géométries manquent dans les données comparées."),
        ("empty_layer" in report["review_reasons"], "Confirmer que la couche vide est attendue."),
        (audit["invalid"] or audit["empty"], "Examiner les géométries signalées avant transmission."),
        (audit["fields_with_gaps"], "Vérifier les champs obligatoires avec le destinataire."),
        (audit["incomplete"], "Contrôle partiel. Examiner le reste de la nouvelle couche."),
    ]
    lines.extend(["", "## Points de contrôle", ""])
    lines.extend([f"- {text}" for flag, text in checks if flag] or ["Aucun signal sur les critères testés."])
    lines += ["", "## Portée", "",
              "Appariement par clé unique fournie. Géométries comparées octet par octet (WKB). "
              "Un changement de précision ou d’ordre des sommets peut suffire à créer un écart. "
              "Seuls les attributs communs hors clé sont comparés. "
              "Le contrôle de la nouvelle couche est plafonné à 1 500 entités. "
              "Les règles métier et la topologie entre entités restent à vérifier."]
    if schema.get("excluded_geopackage_fid"):
        lines.append("Les numéros de ligne fid des deux GeoPackage sont exclus de la comparaison des attributs.")
    return "\n".join(lines) + "\n"
