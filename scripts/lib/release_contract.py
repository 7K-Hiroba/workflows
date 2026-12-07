"""Small coordinate helpers for independently versioned release components."""

from __future__ import annotations

from typing import Any

MEDIA = {
    "package": "application/vnd.inari.catalog.package.v1+yaml",
    "template": "application/vnd.inari.template.v1",
    "chart": "application/vnd.cncf.helm.chart.v1",
    "smoke": "application/vnd.inari.smoke.suite.v1+yaml",
    "ui": "application/vnd.inari.extension.ui.v1",
}


def release_tag(component: dict[str, Any], version: str | None = None) -> str:
    identity = component.get("releaseComponent", component["name"])
    return f"{identity}-v{version or component['version']}"


def artifact_key(component: dict[str, Any]) -> str:
    kind = component["kind"]
    if kind == "ui":
        return "extension-ui"
    if kind == "extension":
        return "extension"
    prefix = {"package": "catalog", "template": "templates"}.get(kind, kind)
    return f"{prefix}-{component['name']}"


def contract(component: dict[str, Any], app: str, registry_prefix: str) -> dict[str, str]:
    """Return immutable OCI coordinates and the matching GitHub Release tag."""
    kind = component["kind"]
    name = component["name"]
    directory = {
        "package": "catalog",
        "template": "templates",
        "chart": "charts",
        "smoke": "smoke",
    }.get(kind)
    if kind == "extension":
        suffix = "extension"
    elif kind == "ui":
        suffix = "extension-ui"
    elif directory is not None:
        suffix = f"{directory}/{name}"
    else:
        raise ValueError(f"unsupported release component kind: {kind}")
    return {
        "key": artifact_key(component),
        "repository": f"{registry_prefix}/{app}/{suffix}",
        "artifactTag": component["version"],
        "releaseTag": release_tag(component),
        "mediaType": MEDIA.get(kind, "application/vnd.oci.image.manifest.v1+json"),
    }
