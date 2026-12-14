import io
import json
import random
import secrets
import urllib.error
import urllib.request
from email.message import Message
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
from faker import Faker
from pytest_mock import MockerFixture

from copier_base_template.copier_tasks import pin_image_digests
from copier_base_template.copier_tasks.pin_image_digests import ImageNotFoundError
from copier_base_template.copier_tasks.pin_image_digests import ImageTagNotFoundError
from copier_base_template.copier_tasks.pin_image_digests import UntaggedImageError
from copier_base_template.copier_tasks.pin_image_digests import UnterminatedHeredocError
from copier_base_template.copier_tasks.pin_image_digests import main
from copier_base_template.copier_tasks.pin_image_digests import pin_images_in_dockerfile
from copier_base_template.copier_tasks.pin_image_digests import resolve_index_digest

from ..vcrpy_fixtures import drop_unneeded_response_headers
from .helpers import SCRIPT_PATH_ROOT
from .helpers import run_copier_task

# Any published tag of any Docker Hub official image would do; the recorded cassette pins the index digest the
# registry served for it when it was recorded.
_ARBITRARY_DOCKER_HUB_OFFICIAL_IMAGE = "python"
_ARBITRARY_DOCKER_HUB_OFFICIAL_IMAGE_TAG = "3.13.18-slim-trixie"
_INDEX_DIGEST_RECORDED_FOR_THAT_TAG = "sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7"
# Likewise any published tag of any public ghcr.io image.
_ARBITRARY_GHCR_IMAGE = "ghcr.io/astral-sh/uv"
_ARBITRARY_GHCR_IMAGE_TAG = "0.13.10"
_INDEX_DIGEST_RECORDED_FOR_THAT_GHCR_TAG = "sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f"
# Likewise any published tag of any mcr.microsoft.com image.
_ARBITRARY_MCR_IMAGE = "mcr.microsoft.com/devcontainers/universal"
_ARBITRARY_MCR_IMAGE_TAG = "6.1.15-noble"
_INDEX_DIGEST_RECORDED_FOR_THAT_MCR_TAG = "sha256:2e679271a5a75d6da7b7271cb90149099e13142da89dd2f7225b23cf36dcc9fb"
_TAG_NO_REGISTRY_PUBLISHES = "no-such-tag-published"
_DOCKER_HUB_OFFICIAL_IMAGE_THAT_DOES_NOT_EXIST = "no-such-image-published"
_GHCR_IMAGE_THAT_DOES_NOT_EXIST = "ghcr.io/no-such-org-published/no-such-image-published"


def _without_registry_tokens_or_cookies(response: dict[str, Any]) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # vcrpy hands this callback a recorded response whose sections hold different value types
    for recorded_header in list(response["headers"]):
        if recorded_header.lower() == "set-cookie":
            del response["headers"][recorded_header]
    body = response["body"]["string"]
    try:
        payload = json.loads(body)
    except ValueError:
        return response
    for token_field in ("token", "access_token"):
        if token_field in payload:
            payload[token_field] = "anonymous-pull-token-removed-from-recording"
    for timestamp_field in ("issued_at", "expires_in"):
        _ = payload.pop(timestamp_field, None)
    response["body"]["string"] = json.dumps(payload).encode()
    return response


def _as_recorded(response: dict[str, Any]) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # vcrpy hands this callback a recorded response whose sections hold different value types
    return drop_unneeded_response_headers(_without_registry_tokens_or_cookies(response))


def _random_error_status_meaning_neither_a_missing_image_nor_a_missing_tag() -> HTTPStatus:
    return random.choice(
        [
            status
            for status in HTTPStatus
            if status.value >= HTTPStatus.BAD_REQUEST
            and status not in (HTTPStatus.NOT_FOUND, HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN)
        ]
    )


def _random_digest() -> str:
    return f"sha256:{secrets.token_hex(32)}"


def _random_platform_flag() -> str:
    return f"--platform=linux/{random.choice(['amd64', 'arm64'])}"


def _random_indentation() -> str:
    return random.choice([" ", "\t"]) * random.randint(1, 4)


def _random_separator_wider_than_one_space() -> str:
    return random.choice(["  ", "\t", " \t", "   "])


def _registry_lookup_answering_from(mocker: MockerFixture) -> dict[tuple[str, str], str]:
    """Replace the registry lookup with one that answers from the returned dict, keyed by (image, tag).

    Asking for an image the dict doesn't hold fails the test, so a test proves which images it looked up.
    """
    digests_by_reference: dict[tuple[str, str], str] = {}

    def digest_for(*, image: str, tag: str) -> str:
        return digests_by_reference[(image, tag)]

    _ = mocker.patch.object(pin_image_digests, resolve_index_digest.__name__, autospec=True, side_effect=digest_for)
    return digests_by_reference


@pytest.fixture
def vcr_config(vcr_config: dict[str, Any]) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # vcrpy's cassette options mix lists and callables
    return {
        **vcr_config,
        "filter_headers": [*vcr_config["filter_headers"], "Authorization"],
        "before_record_response": _as_recorded,
    }


@pytest.mark.vcr
class TestResolveIndexDigest:
    """Tests for resolve_index_digest directly.

    It wraps the image registries' HTTP APIs, so it is tested against traffic recorded from them, except for a response
    no registry can be made to give on demand, which is simulated.
    """

    def test_When_resolving_a_docker_hub_official_image_tag__Then_the_tag_multi_platform_index_digest_is_returned(
        self,
    ):
        digest = resolve_index_digest(
            image=_ARBITRARY_DOCKER_HUB_OFFICIAL_IMAGE, tag=_ARBITRARY_DOCKER_HUB_OFFICIAL_IMAGE_TAG
        )

        assert digest == _INDEX_DIGEST_RECORDED_FOR_THAT_TAG

    def test_When_resolving_a_ghcr_image_tag__Then_the_tag_multi_platform_index_digest_is_returned(self):
        digest = resolve_index_digest(image=_ARBITRARY_GHCR_IMAGE, tag=_ARBITRARY_GHCR_IMAGE_TAG)

        assert digest == _INDEX_DIGEST_RECORDED_FOR_THAT_GHCR_TAG

    def test_When_resolving_a_tag_the_registry_does_not_publish__Then_an_error_names_the_image_and_tag(self):
        with pytest.raises(
            ImageTagNotFoundError, match=rf"{_ARBITRARY_DOCKER_HUB_OFFICIAL_IMAGE}.*{_TAG_NO_REGISTRY_PUBLISHES}"
        ):
            _ = resolve_index_digest(image=_ARBITRARY_DOCKER_HUB_OFFICIAL_IMAGE, tag=_TAG_NO_REGISTRY_PUBLISHES)

    def test_When_resolving_a_docker_hub_official_image_that_does_not_exist__Then_an_error_names_the_image(self):
        with pytest.raises(ImageNotFoundError, match=_DOCKER_HUB_OFFICIAL_IMAGE_THAT_DOES_NOT_EXIST):
            _ = resolve_index_digest(
                image=_DOCKER_HUB_OFFICIAL_IMAGE_THAT_DOES_NOT_EXIST, tag=_ARBITRARY_DOCKER_HUB_OFFICIAL_IMAGE_TAG
            )

    def test_Given_the_registry_answers_the_manifest_request_with_another_error_status__When_resolving__Then_that_error_propagates(
        self, mocker: MockerFixture
    ):
        error_status = _random_error_status_meaning_neither_a_missing_image_nor_a_missing_tag()

        def token_then_error(request: str | urllib.request.Request) -> io.BytesIO:
            if isinstance(request, str):
                return io.BytesIO(json.dumps({"token": "any-token"}).encode())
            raise urllib.error.HTTPError(request.full_url, error_status, error_status.phrase, Message(), None)

        _ = mocker.patch.object(
            urllib.request, urllib.request.urlopen.__name__, autospec=True, side_effect=token_then_error
        )

        with pytest.raises(urllib.error.HTTPError, match=rf"HTTP Error {error_status.value}:"):
            _ = resolve_index_digest(
                image=_ARBITRARY_DOCKER_HUB_OFFICIAL_IMAGE, tag=_ARBITRARY_DOCKER_HUB_OFFICIAL_IMAGE_TAG
            )

    def test_When_resolving_a_ghcr_image_that_does_not_exist__Then_an_error_names_the_image(self):
        with pytest.raises(ImageNotFoundError, match=_GHCR_IMAGE_THAT_DOES_NOT_EXIST):
            _ = resolve_index_digest(image=_GHCR_IMAGE_THAT_DOES_NOT_EXIST, tag=_ARBITRARY_GHCR_IMAGE_TAG)

    def test_When_resolving_an_mcr_image_tag__Then_the_tag_multi_platform_index_digest_is_returned(self):
        digest = resolve_index_digest(image=_ARBITRARY_MCR_IMAGE, tag=_ARBITRARY_MCR_IMAGE_TAG)

        assert digest == _INDEX_DIGEST_RECORDED_FOR_THAT_MCR_TAG


class TestPinImagesInDockerfile:
    """Tests for pin_images_in_dockerfile directly.

    The command line looks digests up in the live registries, which a test running it as a subprocess can't replace
    with recordings, so these tests call the pinning directly with the lookup replaced.
    """

    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path, mocker: MockerFixture):
        self.faker = faker
        self.dockerfile = tmp_path / "Dockerfile"
        self.digests_by_reference = _registry_lookup_answering_from(mocker)

    def _published_image_tag(self) -> tuple[str, str, str]:
        image = self.faker.word()
        tag = self.faker.numerify("#.##.#")
        digest = _random_digest()
        self.digests_by_reference[(image, tag)] = digest
        return image, tag, digest

    def test_When_a_from_line_names_an_image_tag_without_a_digest__Then_it_is_pinned_to_the_tag_index_digest(self):
        image, tag, digest = self._published_image_tag()
        _ = self.dockerfile.write_text(f"FROM {image}:{tag}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM {image}:{tag}@{digest}\n"

    def test_When_a_from_line_names_a_build_stage__Then_the_image_is_pinned_and_the_stage_name_kept(self):
        image, tag, digest = self._published_image_tag()
        stage = self.faker.word()
        _ = self.dockerfile.write_text(f"FROM {image}:{tag} AS {stage}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM {image}:{tag}@{digest} AS {stage}\n"

    def test_When_a_from_line_already_pins_a_digest__Then_it_is_left_as_it_is(self):
        image = self.faker.word()
        tag = self.faker.numerify("#.##.#")
        pinned_from_line = f"FROM {image}:{tag}@{_random_digest()}\n"
        _ = self.dockerfile.write_text(pinned_from_line)

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == pinned_from_line

    def test_When_a_from_line_names_an_image_without_a_tag__Then_an_error_names_the_image(self):
        image = self.faker.word()
        _ = self.dockerfile.write_text(f"FROM {image}\n")

        with pytest.raises(UntaggedImageError, match=image):
            pin_images_in_dockerfile(dockerfile=self.dockerfile)

    def test_When_a_from_line_names_an_image_without_a_tag_and_declares_a_stage__Then_an_error_names_the_image(self):
        image = self.faker.word()
        stage_named_unlike_the_image = f"{image}-stage"
        _ = self.dockerfile.write_text(f"FROM {image} AS {stage_named_unlike_the_image}\n")

        with pytest.raises(UntaggedImageError, match=image):
            pin_images_in_dockerfile(dockerfile=self.dockerfile)

    def test_When_a_from_line_names_an_earlier_build_stage__Then_it_is_left_as_it_is(self):
        image, tag, digest = self._published_image_tag()
        stage = self.faker.word()
        _ = self.dockerfile.write_text(f"FROM {image}:{tag} AS {stage}\nFROM {stage}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM {image}:{tag}@{digest} AS {stage}\nFROM {stage}\n"

    def test_When_a_from_line_names_an_image_without_a_tag_that_a_later_line_declares_as_a_stage__Then_an_error_names_the_image(
        self,
    ):
        untagged_image = self.faker.word()
        later_image, later_tag, _ = self._published_image_tag()
        _ = self.dockerfile.write_text(f"FROM {untagged_image}\nFROM {later_image}:{later_tag} AS {untagged_image}\n")

        with pytest.raises(UntaggedImageError, match=untagged_image):
            pin_images_in_dockerfile(dockerfile=self.dockerfile)

    def test_When_a_from_line_starts_from_scratch__Then_it_is_left_as_it_is_and_the_other_images_are_pinned(self):
        image, tag, digest = self._published_image_tag()
        _ = self.dockerfile.write_text(f"FROM {image}:{tag}\nFROM scratch\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM {image}:{tag}@{digest}\nFROM scratch\n"

    def test_When_a_from_line_carries_a_flag__Then_the_image_is_pinned_and_the_flag_kept(self):
        image, tag, digest = self._published_image_tag()
        flag = _random_platform_flag()
        _ = self.dockerfile.write_text(f"FROM {flag} {image}:{tag}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM {flag} {image}:{tag}@{digest}\n"

    def test_When_a_from_line_names_a_build_stage_declared_on_a_line_carrying_a_flag__Then_it_is_left_as_it_is(self):
        image, tag, digest = self._published_image_tag()
        flag = _random_platform_flag()
        stage = self.faker.word()
        _ = self.dockerfile.write_text(f"FROM {flag} {image}:{tag} AS {stage}\nFROM {stage}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM {flag} {image}:{tag}@{digest} AS {stage}\nFROM {stage}\n"

    def test_When_a_from_line_spells_its_keyword_in_lowercase__Then_the_image_is_pinned_and_the_spelling_kept(self):
        image, tag, digest = self._published_image_tag()
        _ = self.dockerfile.write_text(f"from {image}:{tag}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"from {image}:{tag}@{digest}\n"

    def test_When_a_from_line_names_a_build_stage_declared_with_a_lowercase_as__Then_it_is_left_as_it_is(self):
        image, tag, digest = self._published_image_tag()
        stage = self.faker.word()
        _ = self.dockerfile.write_text(f"FROM {image}:{tag} as {stage}\nFROM {stage}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM {image}:{tag}@{digest} as {stage}\nFROM {stage}\n"

    def test_When_a_lowercase_from_line_names_an_image_without_a_tag__Then_an_error_names_the_image(self):
        image = self.faker.word()
        _ = self.dockerfile.write_text(f"from {image}\n")

        with pytest.raises(UntaggedImageError, match=image):
            pin_images_in_dockerfile(dockerfile=self.dockerfile)

    def test_When_a_from_line_is_indented__Then_the_image_is_pinned_and_the_indentation_kept(self):
        image, tag, digest = self._published_image_tag()
        indentation = _random_indentation()
        _ = self.dockerfile.write_text(f"{indentation}FROM {image}:{tag}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"{indentation}FROM {image}:{tag}@{digest}\n"

    def test_When_an_indented_from_line_names_an_image_without_a_tag__Then_an_error_names_the_image(self):
        image = self.faker.word()
        _ = self.dockerfile.write_text(f"{_random_indentation()}FROM {image}\n")

        with pytest.raises(UntaggedImageError, match=image):
            pin_images_in_dockerfile(dockerfile=self.dockerfile)

    def test_When_a_from_line_names_a_build_stage_declared_on_an_indented_line__Then_it_is_left_as_it_is(self):
        image, tag, digest = self._published_image_tag()
        indentation = _random_indentation()
        stage = self.faker.word()
        _ = self.dockerfile.write_text(f"{indentation}FROM {image}:{tag} AS {stage}\nFROM {stage}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"{indentation}FROM {image}:{tag}@{digest} AS {stage}\nFROM {stage}\n"

    def test_When_a_from_line_names_in_lowercase_a_build_stage_declared_with_capitals__Then_it_is_left_as_it_is(self):
        image, tag, digest = self._published_image_tag()
        stage = self.faker.word()
        _ = self.dockerfile.write_text(f"FROM {image}:{tag} AS {stage.capitalize()}\nFROM {stage}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM {image}:{tag}@{digest} AS {stage.capitalize()}\nFROM {stage}\n"

    def test_When_a_from_line_names_with_capitals_a_build_stage_declared_in_lowercase__Then_it_is_left_as_it_is(self):
        image, tag, digest = self._published_image_tag()
        stage = self.faker.word()
        _ = self.dockerfile.write_text(f"FROM {image}:{tag} AS {stage}\nFROM {stage.capitalize()}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM {image}:{tag}@{digest} AS {stage}\nFROM {stage.capitalize()}\n"

    def test_When_a_from_line_separates_its_tokens_by_more_than_one_space__Then_the_image_is_pinned_and_the_separators_kept(
        self,
    ):
        image, tag, digest = self._published_image_tag()
        stage = self.faker.word()
        first, second, third = (_random_separator_wider_than_one_space() for _ in range(3))
        _ = self.dockerfile.write_text(f"FROM{first}{image}:{tag}{second}AS{third}{stage}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM{first}{image}:{tag}@{digest}{second}AS{third}{stage}\n"

    def test_When_a_from_line_separating_its_tokens_by_more_than_one_space_names_an_image_without_a_tag__Then_an_error_names_the_image(
        self,
    ):
        image = self.faker.word()
        _ = self.dockerfile.write_text(f"FROM{_random_separator_wider_than_one_space()}{image}\n")

        with pytest.raises(UntaggedImageError, match=image):
            pin_images_in_dockerfile(dockerfile=self.dockerfile)

    def test_When_a_from_line_names_a_build_stage_declared_with_more_than_one_space_around_as__Then_it_is_left_as_it_is(
        self,
    ):
        image, tag, digest = self._published_image_tag()
        stage = self.faker.word()
        before, after = _random_separator_wider_than_one_space(), _random_separator_wider_than_one_space()
        _ = self.dockerfile.write_text(f"FROM {image}:{tag}{before}AS{after}{stage}\nFROM {stage}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM {image}:{tag}@{digest}{before}AS{after}{stage}\nFROM {stage}\n"

    def test_When_a_heredoc_body_holds_a_line_reading_like_an_untagged_from__Then_the_dockerfile_is_left_as_it_is(self):
        dockerfile_text = f"FROM scratch\nCOPY <<EOF /query.sql\nSELECT *\n  from {self.faker.word()}\nEOF\n"
        _ = self.dockerfile.write_text(dockerfile_text)

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == dockerfile_text

    @pytest.mark.parametrize(
        ("opening", "closing"),
        [
            pytest.param("<<EOF", "EOF", id="plain"),
            pytest.param('<<"EOF"', "EOF", id="double-quoted-delimiter"),
            pytest.param("<<'EOF'", "EOF", id="single-quoted-delimiter"),
            pytest.param("<<-EOF", "\tEOF", id="dash-strips-tabs-before-the-closing-delimiter"),
        ],
    )
    def test_When_a_heredoc_body_holds_a_tagged_from_line__Then_the_body_is_left_as_it_is_and_the_from_line_after_it_is_pinned(
        self, opening: str, closing: str
    ):
        payload_image = self.faker.word()
        payload_tag = self.faker.numerify("#.##.#")
        image, tag, digest = self._published_image_tag()
        heredoc = f"RUN cat > /notes.txt {opening}\nFROM {payload_image}:{payload_tag}\n{closing}\n"
        _ = self.dockerfile.write_text(f"FROM scratch\n{heredoc}FROM {image}:{tag}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM scratch\n{heredoc}FROM {image}:{tag}@{digest}\n"

    @pytest.mark.parametrize(
        "line_mentioning_a_heredoc_opening",
        [
            pytest.param("# Example delimiter: <<EOF", id="comment"),
            pytest.param('LABEL usage="<<EOF"', id="instruction-that-takes-no-heredoc"),
        ],
    )
    def test_When_a_line_that_cannot_open_a_heredoc_mentions_a_heredoc_opening__Then_the_from_line_after_it_is_pinned(
        self, line_mentioning_a_heredoc_opening: str
    ):
        image, tag, digest = self._published_image_tag()
        _ = self.dockerfile.write_text(f"{line_mentioning_a_heredoc_opening}\nFROM {image}:{tag}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"{line_mentioning_a_heredoc_opening}\nFROM {image}:{tag}@{digest}\n"

    def test_When_a_comment_mentions_a_heredoc_opening_before_a_from_line_naming_an_image_without_a_tag__Then_an_error_names_the_image(
        self,
    ):
        image = self.faker.word()
        _ = self.dockerfile.write_text(f"# Example delimiter: <<EOF\nFROM {image}\n")

        with pytest.raises(UntaggedImageError, match=image):
            pin_images_in_dockerfile(dockerfile=self.dockerfile)

    def test_When_a_heredoc_delimiter_holds_punctuation__Then_the_body_ends_at_the_whole_delimiter_and_the_from_line_after_it_is_pinned(
        self,
    ):
        image, tag, digest = self._published_image_tag()
        heredoc = "COPY <<file.txt /file.txt\nhello\nfile.txt\n"
        _ = self.dockerfile.write_text(f"FROM scratch\n{heredoc}FROM {image}:{tag}\n")

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == f"FROM scratch\n{heredoc}FROM {image}:{tag}@{digest}\n"

    def test_When_a_run_line_quotes_text_reading_like_a_heredoc_opening_that_never_closes__Then_an_error_names_the_delimiter_and_its_line(
        self,
    ):
        delimiter = self.faker.word().upper()
        image, tag, _ = self._published_image_tag()
        lines_before_the_opening = ["FROM scratch", "WORKDIR /app"]
        opening_line_number = len(lines_before_the_opening) + 1
        _ = self.dockerfile.write_text(
            "\n".join([*lines_before_the_opening, f'RUN echo "<<{delimiter}"', f"FROM {image}:{tag}"]) + "\n"
        )

        with pytest.raises(UnterminatedHeredocError, match=rf"<<{delimiter}\b.*\bline {opening_line_number}\b"):
            pin_images_in_dockerfile(dockerfile=self.dockerfile)

    def test_When_a_dockerfile_has_several_from_lines__Then_each_image_is_pinned(self):
        builder_image, builder_tag, builder_digest = self._published_image_tag()
        runtime_image, runtime_tag, runtime_digest = self._published_image_tag()
        _ = self.dockerfile.write_text(
            f"FROM {builder_image}:{builder_tag}\nRUN true\nFROM {runtime_image}:{runtime_tag}\n"
        )

        pin_images_in_dockerfile(dockerfile=self.dockerfile)

        assert self.dockerfile.read_text() == (
            f"FROM {builder_image}:{builder_tag}@{builder_digest}\nRUN true\nFROM {runtime_image}:{runtime_tag}@{runtime_digest}\n"
        )


class TestMain:
    """Tests for main directly.

    Run as a subprocess it would look digests up in the live registries, which recordings can't stand in for there.
    """

    @pytest.fixture(autouse=True)
    def _setup(self, faker: Faker, tmp_path: Path, mocker: MockerFixture):
        self.faker = faker
        self.tmp_path = tmp_path
        self.digests_by_reference = _registry_lookup_answering_from(mocker)

    def test_When_pinning_a_dockerfile__Then_its_from_lines_are_pinned(self):
        image = self.faker.word()
        tag = self.faker.numerify("#.##.#")
        digest = _random_digest()
        self.digests_by_reference[(image, tag)] = digest
        dockerfile = self.tmp_path / "Dockerfile"
        _ = dockerfile.write_text(f"FROM {image}:{tag}\n")

        main(["pin", "--dockerfile", str(dockerfile)])

        assert dockerfile.read_text() == f"FROM {image}:{tag}@{digest}\n"

    def test_When_pinning_a_dockerfile_that_does_not_exist__Then_it_exits_with_an_error_naming_the_file(
        self, capsys: pytest.CaptureFixture[str]
    ):
        missing_dockerfile = self.tmp_path / "Dockerfile"

        with pytest.raises(SystemExit) as raised:  # noqa: PT011 # argparse reports every usage error as a bare SystemExit; the message is checked on stderr below
            main(["pin", "--dockerfile", str(missing_dockerfile)])

        assert raised.value.code != 0
        assert str(missing_dockerfile) in capsys.readouterr().err

    def test_When_looking_up_an_image_tag__Then_the_reference_pinned_to_its_digest_is_printed(
        self, capsys: pytest.CaptureFixture[str]
    ):
        image = self.faker.word()
        tag = self.faker.numerify("#.##.#")
        digest = _random_digest()
        self.digests_by_reference[(image, tag)] = digest

        main(["lookup", f"{image}:{tag}"])

        assert capsys.readouterr().out == f"{image}:{tag}@{digest}\n"


def test_When_run_as_a_script_on_a_dockerfile_that_does_not_exist__Then_it_exits_with_an_error_naming_the_file(
    tmp_path: Path,
):
    missing_dockerfile = tmp_path / "Dockerfile"

    result = run_copier_task(SCRIPT_PATH_ROOT / "pin_image_digests.py", "pin", "--dockerfile", str(missing_dockerfile))

    assert result.returncode != 0
    assert str(missing_dockerfile) in result.stderr
