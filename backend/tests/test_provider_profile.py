"""Public provider links must not point at local addresses."""

import pytest
from providers.profile import Profile
from pydantic import ValidationError


@pytest.mark.parametrize(
    "host",
    ["0177.0.0.1", "0x7f.0.0.1", "0177.0.0.1.", "\u0660\u0661\u0667\u0667.0.0.1"],
)
def test_profile_rejects_ambiguous_numeric_hosts(host: str) -> None:
    with pytest.raises(ValidationError, match="Expected a public hostname"):
        Profile(
            kind="direct",
            description="Provider",
            docs=f"https://{host}/docs",
            homepage="https://provider.example/",
        )


def test_profile_accepts_public_domain_with_numeric_label() -> None:
    profile = Profile(
        kind="direct",
        description="Provider",
        docs="https://v2.provider.example/docs",
        homepage="https://provider.example/",
    )
    assert profile.docs == "https://v2.provider.example/docs"


@pytest.mark.parametrize(
    ("host", "error"),
    [
        ("127.0.0.1", "Expected a public address"),
        ("10.0.0.1", "Expected a public address"),
        ("service.internal", "Expected a public hostname"),
    ],
)
def test_profile_rejects_private_hosts(host: str, error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        Profile(
            kind="direct",
            description="Provider",
            docs=f"https://{host}/docs",
            homepage="https://provider.example/",
        )


def test_profile_accepts_public_ip_address() -> None:
    profile = Profile(
        kind="direct",
        description="Provider",
        docs="https://8.8.8.8/docs",
        homepage="https://provider.example/",
    )
    assert profile.docs == "https://8.8.8.8/docs"


def test_profile_rejects_non_https_port():
    with pytest.raises(ValidationError, match="Unexpected source port"):
        Profile(
            kind="direct",
            description="Provider",
            docs="https://docs.example:5000/",
            homepage="https://provider.example/",
        )
