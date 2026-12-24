"""Request capabilities must describe one permitted delivery path at a time."""

from catalog_sync.discovery import summarize
from config.settings import FeaturePolicy
from models.capabilities import Capabilities
from models.discovery import discover_profile


def test_disabling_image_generation_preserves_chat_on_a_mixed_model():
    caps = Capabilities(
        outputs=("text", "image"),
        image=Capabilities(protocol="openai_images", outputs=("image",)),
    )
    features = FeaturePolicy(models={"mixed": {"image_generation": False}})

    def profile(model, media=None):
        return discover_profile(
            caps, features, model, {}, codex=False, policy=None, alias=None, media=media
        )

    assert profile("mixed", "image") is None
    chat, image = summarize({profile("mixed"): 1, profile("unrestricted", "image"): 1})[
        "variants"
    ]
    assert chat["output_modalities"] == ("text",)
    assert "modalities" not in chat["parameters"]
    assert image["output_modalities"] == ("image",)
    assert "image" in image["parameters"]
    assert "stream" not in image["parameters"]
    assert caps.outputs == ("text", "image")


def test_image_restriction_does_not_hide_a_dedicated_video_variant():
    caps = Capabilities(
        outputs=("image",),
        video=Capabilities(protocol="video", outputs=("video",)),
    )
    shape = discover_profile(
        caps,
        FeaturePolicy(defaults={"image_generation": False}),
        "mixed",
        {},
        codex=False,
        policy=None,
        alias=None,
        media="video",
    )
    assert shape is not None
    assert summarize({shape: 1})["variants"][0]["output_modalities"] == ("video",)
