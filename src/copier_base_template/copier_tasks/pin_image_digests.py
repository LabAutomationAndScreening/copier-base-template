import json
import urllib.error
import urllib.request
from http import HTTPStatus

# Asking for a multi-platform index (OCI or Docker's older manifest list) makes the registry answer with the digest the
# tag itself points to, not the digest of one platform's image inside it.
MULTI_PLATFORM_INDEX_MEDIA_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)


class ImageTagNotFoundError(Exception):
    def __init__(self, *, image: str, tag: str) -> None:
        super().__init__(f"{image}:{tag} is not published")


class ImageNotFoundError(Exception):
    def __init__(self, *, image: str) -> None:
        super().__init__(f"{image} doesn't exist, or isn't public")


def resolve_index_digest(*, image: str, tag: str) -> str:
    if image.startswith("ghcr.io/"):
        registry = "ghcr.io"
        repository = image.removeprefix("ghcr.io/")
        token_url = f"https://ghcr.io/token?scope=repository:{repository}:pull"
    else:
        registry = "registry-1.docker.io"
        repository = f"library/{image}"
        token_url = f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repository}:pull"
    try:
        with urllib.request.urlopen(token_url) as token_response:  # noqa: S310 # https URLs on fixed registry hosts
            token = json.load(token_response)["token"]
        manifest_request = urllib.request.Request(
            f"https://{registry}/v2/{repository}/manifests/{tag}",
            method="HEAD",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": ", ".join(MULTI_PLATFORM_INDEX_MEDIA_TYPES),
            },
        )
        with urllib.request.urlopen(manifest_request) as manifest_response:  # noqa: S310 # https URLs on fixed registry hosts
            return manifest_response.headers["Docker-Content-Digest"]  # pyrefly: ignore[no-any-return-explicit] # http.client types header values as Any; registries always send this header on a manifest HEAD
    except urllib.error.HTTPError as error:
        # Registries answer a repository that doesn't exist the same way as one that isn't public: Docker Hub refuses
        # the manifest request, ghcr.io refuses the pull token itself.
        if error.code == HTTPStatus.UNAUTHORIZED:
            raise ImageNotFoundError(image=image) from error
        if error.code == HTTPStatus.FORBIDDEN:
            raise ImageNotFoundError(image=image) from error
        if error.code == HTTPStatus.NOT_FOUND:
            raise ImageTagNotFoundError(image=image, tag=tag) from error
        raise
