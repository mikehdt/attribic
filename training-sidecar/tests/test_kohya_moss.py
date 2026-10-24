"""Tests for the Kohya provider's MOSS-Image support: component flags, the
fixed pretraining timestep recipe, ConvRot int8 (not fp8), H2D-only block
swap, and sample lines (`--l` CFG plus the USERGUIDE negative).
"""

from pathlib import Path

import pytest

from models import DatasetEntry, ProviderType, StartJobRequest
from providers.kohya import KohyaProvider


@pytest.fixture
def provider() -> KohyaProvider:
    return KohyaProvider("nonexistent-sd-scripts-path")


def make_request(
    tmp_path: Path, hyperparameters: dict = None, sample_prompts=()
) -> StartJobRequest:
    hp = {
        "model_paths": {
            "checkpoint": str(tmp_path / "moss_image_base_bf16.safetensors"),
            "qwen": str(tmp_path / "qwen3.5_9b_int8_convrot.safetensors"),
            "vae": str(tmp_path / "flux2-vae_small.safetensors"),
        },
        "timestep_type": "sigma",
        "discrete_flow_shift": 1.0,
    }
    hp.update(hyperparameters or {})
    return StartJobRequest(
        project_path=str(tmp_path),
        provider=ProviderType.KOHYA,
        base_model="moss-image",
        output_path=str(tmp_path / "loras"),
        output_name="demo",
        datasets=[DatasetEntry(path=str(tmp_path / "imgs"), num_repeats=5)],
        hyperparameters=hp,
        sample_prompts=list(sample_prompts),
    )


def build_args(provider, request, tmp_path: Path) -> list[str]:
    return provider._build_cli_args(request, "dataset.toml", str(tmp_path))


class TestMossCliArgs:
    def test_component_flags_and_module(self, provider, tmp_path):
        args = build_args(provider, make_request(tmp_path), tmp_path)
        assert (
            f"--pretrained_model_name_or_path={tmp_path / 'moss_image_base_bf16.safetensors'}"
            in args
        )
        assert (
            f"--text_encoder={tmp_path / 'qwen3.5_9b_int8_convrot.safetensors'}"
            in args
        )
        assert f"--vae={tmp_path / 'flux2-vae_small.safetensors'}" in args
        assert "--network_module=networks.lora_generic" in args

    def test_pretraining_timestep_recipe(self, provider, tmp_path):
        args = build_args(provider, make_request(tmp_path), tmp_path)
        for flag in (
            "--timestep_sampling=sigma",
            "--discrete_flow_shift=1",
            "--weighting_scheme=logit_normal",
            "--logit_mean=-1.09",
            "--logit_std=0.95",
        ):
            assert flag in args

    def test_int8_maps_to_convrot_never_fp8(self, provider, tmp_path):
        args = build_args(
            provider,
            make_request(tmp_path, {"transformer_quantization": "int8"}),
            tmp_path,
        )
        assert "--convrot_int8" in args
        assert not any(a.startswith("--fp8") for a in args)

        stale = make_request(
            tmp_path,
            {
                "transformer_quantization": "float8",
                "text_encoder_quantization": "float8",
            },
        )
        args = build_args(provider, stale, tmp_path)
        assert not any(a.startswith(("--fp8", "--convrot")) for a in args)

    def test_block_swap_uses_h2d_only(self, provider, tmp_path):
        args = build_args(
            provider, make_request(tmp_path, {"blocks_to_swap": 20}), tmp_path
        )
        assert "--blocks_to_swap=20" in args
        assert "--block_swap_h2d_only" in args

        no_ckpt = make_request(
            tmp_path, {"blocks_to_swap": 20, "gradient_checkpointing": False}
        )
        assert "--block_swap_h2d_only" not in build_args(
            provider, no_ckpt, tmp_path
        )

    def test_swap_capped_at_40(self, provider, tmp_path):
        request = make_request(tmp_path, {"blocks_to_swap": 41})
        errors = provider.validate_request(request)
        assert any("at most 40" in e for e in errors)


class TestMossSamples:
    def test_cfg_negative_and_no_sampler(self, provider, tmp_path):
        request = make_request(
            tmp_path,
            {"sample_steps": 30, "guidance_scale": 4, "sample_every_n_epochs": 1},
            sample_prompts=["a red bicycle", "a sign reading OPEN --n blurry"],
        )
        args = build_args(provider, request, tmp_path)
        prompt_file = next(a for a in args if a.startswith("--sample_prompts="))
        lines = (
            Path(prompt_file.split("=", 1)[1]).read_text(encoding="utf-8").splitlines()
        )
        assert "--s 30" in lines[0] and "--l 4" in lines[0]
        assert lines[0].endswith("--n worst quality, bad anatomy, watermark, jpeg artifact")
        # A prompt's own negative wins.
        assert lines[1].count("--n ") == 1
        assert not any(a.startswith("--sample_sampler") for a in args)
