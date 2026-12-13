import json
import urllib.request

# Asking for a multi-platform index (OCI or Docker's older manifest list) makes the registry answer with the digest the
# tag itself points to, not the digest of one platform's image inside it.
MULTI_PLATFORM_INDEX_MEDIA_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)


def resolve_index_digest(*, image: str, tag: str) -> str:
    repository = f"library/{image}"
    token_url = f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repository}:pull"
    with urllib.request.urlopen(token_url) as token_response:
        token = json.load(token_response)["token"]
    manifest_request = urllib.request.Request(
        f"https://registry-1.docker.io/v2/{repository}/manifests/{tag}",
        method="HEAD",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": ", ".join(MULTI_PLATFORM_INDEX_MEDIA_TYPES),
        },
    )
    with urllib.request.urlopen(manifest_request) as manifest_response:  # noqa: S310 # fixed https URL built from constants
        return manifest_response.headers["Docker-Content-Digest"]  # pyrefly: ignore[no-any-return-explicit] # http.client types header values as Any; registries always send this header on a manifest HEAD
