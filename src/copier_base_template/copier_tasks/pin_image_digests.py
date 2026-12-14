import argparse
import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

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


class UntaggedImageError(Exception):
    def __init__(self, *, image: str) -> None:
        super().__init__(f"{image} names no tag, so there is no digest to pin it to")


class UnterminatedHeredocError(Exception):
    def __init__(self, *, delimiter: str, line_number: int) -> None:
        super().__init__(
            f"the heredoc <<{delimiter} opened on line {line_number} never closes, so the lines after it can't be told "
            f"apart from its body; if <<{delimiter} there is quoted text rather than a heredoc, write it another way"
        )


@dataclass(frozen=True)
class _Registry:
    api_host: str
    # The endpoint that issues an anonymous pull token; None for a registry that serves public manifests without one
    auth_url_template: str | None


_DOCKER_HUB = _Registry(
    api_host="registry-1.docker.io",
    auth_url_template="https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repository}:pull",
)
_REGISTRIES_BY_IMAGE_PREFIX = {
    "ghcr.io/": _Registry(
        api_host="ghcr.io", auth_url_template="https://ghcr.io/token?scope=repository:{repository}:pull"
    ),
    "mcr.microsoft.com/": _Registry(api_host="mcr.microsoft.com", auth_url_template=None),
}


def _registry_and_repository(image: str) -> tuple[_Registry, str]:
    for prefix, registry in _REGISTRIES_BY_IMAGE_PREFIX.items():
        if image.startswith(prefix):
            return registry, image.removeprefix(prefix)
    # TODO: support Docker Hub images outside the official library (e.g. bitnami/redis). They get the library/ prefix
    # too, so the registry refuses them and they fail as ImageNotFoundError, naming an image that does exist. Every
    # Docker Hub image the templates render so far is an official one.
    return _DOCKER_HUB, f"library/{image}"


def _anonymous_pull_token(*, registry: _Registry, repository: str) -> str | None:
    if registry.auth_url_template is None:
        return None
    token_url = registry.auth_url_template.format(repository=repository)
    with urllib.request.urlopen(token_url) as token_response:  # noqa: S310 # https URLs on fixed registry hosts
        token = json.load(token_response)["token"]
    assert isinstance(token, str), f"{token_url} answered with a token that isn't a string: {token!r}"
    return token


def resolve_index_digest(*, image: str, tag: str) -> str:
    registry, repository = _registry_and_repository(image)
    headers: dict[str, str] = {"Accept": ", ".join(MULTI_PLATFORM_INDEX_MEDIA_TYPES)}
    try:
        token = _anonymous_pull_token(registry=registry, repository=repository)
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        manifest_request = urllib.request.Request(
            f"https://{registry.api_host}/v2/{repository}/manifests/{tag}", method="HEAD", headers=headers
        )
        with urllib.request.urlopen(manifest_request) as manifest_response:  # noqa: S310 # https URLs on fixed registry hosts
            digest = manifest_response.headers["Docker-Content-Digest"]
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
    else:
        assert isinstance(digest, str), f"{registry.api_host} sent no Docker-Content-Digest header for {image}:{tag}"
        return digest


# A FROM line may be indented, may separate its tokens by any run of spaces and tabs, and may carry flags such as
# --platform=linux/amd64 before its image. Dockerfile keywords are case-insensitive, so FROM and AS match in any case.
# Pinning keeps the line's own indentation, separators and spelling.
_FROM_LINE = re.compile(
    r"^(?P<indentation>[ \t]*)(?P<keyword>FROM)(?P<flags>(?:[ \t]+--\S+)*)(?P<separator>[ \t]+)"
    r"(?P<image>(?!--)[^\s:@]+):(?P<tag>[^\s@]+)(?P<rest>(?:[ \t].*)?)$",
    re.MULTILINE | re.IGNORECASE,
)
_UNTAGGED_FROM_LINE = re.compile(
    r"^[ \t]*FROM(?:[ \t]+--\S+)*[ \t]+(?P<image>(?!--)[^\s:@]+)(?:[ \t]+AS[ \t]+\S+)?$", re.MULTILINE | re.IGNORECASE
)
# Docker's reserved name for an empty base image, which no registry serves, so it has no digest
_EMPTY_BASE_IMAGE = "scratch"
_STAGE_NAME = re.compile(
    r"^[ \t]*FROM(?:[ \t]+--\S+)*[ \t]+\S+[ \t]+AS[ \t]+(?P<stage>\S+)$", re.MULTILINE | re.IGNORECASE
)


# A heredoc opens with <<DELIMITER, <<"DELIMITER" or <<'DELIMITER' (<<- strips leading tabs from the lines before
# comparing them with the delimiter), and its body runs until a line that is the delimiter alone. The delimiter is a
# whole shell word, so it may hold punctuation such as the dot in file.txt.
_HEREDOC_OPENING = re.compile(r"<<(?P<strip_tabs>-?)(?P<quote>[\"']?)(?P<delimiter>[^\s\"'<>|&;]+)(?P=quote)")
# Only RUN, COPY and ADD take heredocs, so an opening anywhere else (a comment, a LABEL's value) is plain text. A
# <<WORD inside a quoted shell string on one of these lines is still read as an opening, since telling it apart would
# mean parsing shell quoting; it then never closes, and the scan fails naming it rather than skipping the rest.
# The templates' rendered Dockerfiles use none of the forms below, so they are left for when one does:
# TODO: consider recognizing heredocs opened by ONBUILD RUN, ONBUILD COPY and ONBUILD ADD. Today their bodies are
# checked as instructions, so a body line reading like an untagged FROM fails the scan.
# TODO: consider tracking heredoc openings across backslash continuation lines (RUN \ followed by a line holding
# <<EOF): BuildKit joins continued lines first, but this scan only looks for an opening on the line that starts with
# RUN, COPY or ADD.
# TODO: consider telling a quoted <<WORD apart from a real heredoc opening. A later line that matches its delimiter (a
# real heredoc's closing line, or a comment such as #END) closes the false opening, and the FROM lines in between are
# silently left unchecked and unpinned.
_INSTRUCTION_TAKING_HEREDOCS = re.compile(r"^[ \t]*(?:RUN|COPY|ADD)[ \t]", re.IGNORECASE)


def _instruction_lines(lines: list[str]) -> Iterator[tuple[int, str]]:
    """Yield the index and text (without its line ending) of each line outside heredoc bodies.

    A heredoc's body is data handed to its instruction, such as a file COPY writes, so a line in it that reads like a
    FROM instruction must be neither checked nor pinned. A line opening several heredocs opens their bodies in order.
    A heredoc still open at the end of the file raises UnterminatedHeredocError instead of silently hiding every line
    after its opening: that is how text the scanner misreads as an opening, such as <<EOF inside a quoted string, shows
    up.
    """
    open_heredocs: list[tuple[re.Match[str], int]] = []
    for index, line in enumerate(lines):
        text = line.rstrip("\r\n")
        if len(open_heredocs) > 0:
            opening, _ = open_heredocs[0]
            candidate_closing = text
            if opening["strip_tabs"] == "-":
                candidate_closing = text.lstrip("\t")
            if candidate_closing == opening["delimiter"]:
                _ = open_heredocs.pop(0)
            continue
        yield index, text
        if _INSTRUCTION_TAKING_HEREDOCS.match(text) is not None:
            open_heredocs.extend((opening, index + 1) for opening in _HEREDOC_OPENING.finditer(text))
    if len(open_heredocs) > 0:
        opening, line_number = open_heredocs[0]
        raise UnterminatedHeredocError(delimiter=opening["delimiter"], line_number=line_number)


def pin_images_in_dockerfile(*, dockerfile: Path) -> None:
    def pinned(from_line: re.Match[str]) -> str:
        image = from_line["image"]
        tag = from_line["tag"]
        digest = resolve_index_digest(image=image, tag=tag)
        return (
            f"{from_line['indentation']}{from_line['keyword']}{from_line['flags']}{from_line['separator']}"
            f"{image}:{tag}@{digest}{from_line['rest']}"
        )

    lines = dockerfile.read_text().splitlines(keepends=True)
    instruction_lines = list(_instruction_lines(lines))
    # A stage name counts only on the FROM lines after the one declaring it, and in any case (BuildKit lowercases both
    # the declared name and the reference), as Docker resolves it
    earlier_stage_names: set[str] = set()
    for _, line in instruction_lines:
        untagged_from_line = _UNTAGGED_FROM_LINE.fullmatch(line)
        if untagged_from_line is not None:
            image = untagged_from_line["image"]
            if image != _EMPTY_BASE_IMAGE:
                if image.lower() not in earlier_stage_names:
                    raise UntaggedImageError(image=image)
        stage_line = _STAGE_NAME.fullmatch(line)
        if stage_line is not None:
            earlier_stage_names.add(stage_line["stage"].lower())
    for index, line in instruction_lines:
        from_line = _FROM_LINE.fullmatch(line)
        if from_line is not None:
            lines[index] = pinned(from_line) + lines[index][len(line) :]
    _ = dockerfile.write_text("".join(lines))


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Pin container image tags to the multi-platform digests they point to."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    pin = commands.add_parser(
        "pin", help="Pin each FROM line's image tag in a Dockerfile that doesn't pin a digest yet."
    )
    _ = pin.add_argument("--dockerfile", required=True)
    lookup = commands.add_parser(
        "lookup", help="Print IMAGE:TAG pinned to its digest, for a template's own image references."
    )
    _ = lookup.add_argument("reference", metavar="IMAGE:TAG")
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _argument_parser()
    args = parser.parse_args(argv)
    if args.command == "lookup":
        image, tag = args.reference.rsplit(":", 1)
        print(f"{image}:{tag}@{resolve_index_digest(image=image, tag=tag)}")  # noqa: T201 # the pinned reference is this command's output
        return
    dockerfile = Path(args.dockerfile)
    if not dockerfile.exists():
        parser.error(f"{dockerfile} not found")
    pin_images_in_dockerfile(dockerfile=dockerfile)


if __name__ == "__main__":
    main()
