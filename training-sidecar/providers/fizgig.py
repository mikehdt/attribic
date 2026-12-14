"""Fizgig training provider (experimental — Krea 2, Anima, MOSS-Image).

shootthesound/Fizgig is not sd-scripts lineage, but it deliberately mimics the
sd-scripts contract everywhere this provider touches it — verified against the
checkout: dataset TOML with `[general]` + flat `[[datasets]]` blocks
(musubi-shaped: image_directory / cache_directory / caption_extension), a
`cache latents -> cache text -> train` pipeline whose scripts skip up-to-date
items (since upstream f9a83e4, 2026-10-01, Krea 2 runs through the shared
family scripts `families/cache.py` / `families/train.py --family <name>`,
as Anima always has), a `steps`-desc tqdm bar with `avr_loss=` in the postfix, `epoch N/M`
lines between epochs, `{output_name}-{epoch:06d}.safetensors` checkpoints,
`{output_name}-NNNNNN-state` resume dirs, and epoch-cadence sample files named
`{output_name}_e{epoch:06d}_{idx:02d}_{ts}_{seed}.png` under
`<output_dir>/sample/` — which is exactly `SAMPLE_NAME_RE`'s grammar. So the
whole `SdScriptsProvider` state machine applies unchanged.

What genuinely differs, and lives here:

- **Plain-python launch.** Fizgig's scripts don't use accelerate (and its venv
  doesn't ship it) — `_spawn_accelerate` is overridden to exec the script
  directly.
- **Epoch-only pacing.** `families/train.py` has `--max_train_epochs` but no
  step-based duration, save or sample cadence. Steps-mode requests are
  rejected up front in `validate_request` rather than silently converted.
- **Provider-side checkpoint retention.** Fizgig has no --save_last_n
  equivalent (its only pruning is resume-state dirs), so max_saves_to_keep
  is enforced here via the `_housekeep_checkpoints` hook — see
  `_prune_epoch_checkpoints` for the landed-file guards.
- **Quantised-base training** is the point of the experiment: `--precision`
  takes bf16 (`none`), int8 (W8A8 forward, exact bf16 gradients), nf4, or
  `auto`, which plans int8-vs-NF4 and the block swap from free VRAM as
  Fizgig's own GUI does. There is no fp8 base any more. torch.compile of the
  transformer blocks is left on Fizgig's `auto` policy (it compiles when the
  run is long enough to repay the warm-up, and never under block swap).
- **Per-model preview recipes.** Samples render on the resident training DiT;
  the optional `turbo_lora` component is the family's speed LoRA, applied at
  render time only. Krea 2 previews always go through it (few-step,
  CFG-free): sampleSteps is forwarded (the form defaults it to 8 there),
  guidanceScale deliberately not — it describes RAW-model CFG. Anima previews
  at full quality with the form's steps, CFG and the model card's negative,
  unless the Turbo LoRA is set, which switches to its own CFG-free recipe.
  MOSS-Image is Anima's full-quality path with no Turbo, rendered on the SFT
  checkpoint (`--preview_checkpoint`) when the optional `preview_dit` is set.
  Sample width/height are global flags rather than per-prompt, so the first
  prompt's size wins.
- **Family options.** Defaults Fizgig's GUI applies but its CLI doesn't
  (MOSS-Image's Clean-end share) ride `--family_option KEY=VALUE`.

Log-grammar deltas: Fizgig logs a save only after it lands ("[save] <path>",
no "saving checkpoint" line first) — intermediate saves get no activity
label, and are confirmed by `_scan_epoch_checkpoints` finding the file — and
ends with "Training complete -> <path>", added to the save-done patterns.
The end of a run also copies the final LoRA to `{output_name}-{epochs:06d}`,
which retention treats as the final save, not an intermediate. Every preview
opens with a "[preview-vram] preview start" line, matched via
`sample_announce_patterns`, so the pause shows the sampling label; its
per-image sampler bar (desc "sampling", total = denoise steps) then drives
the determinate bar and — via `sample_bar_counts_images` — the image count,
since Fizgig echoes no per-image "prompt:" blocks. A Sample-at-Start render
happens before the training bar exists, so `_preparing_phase_for` maps the
announce to the same label on the preparing path.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Optional

import asyncio

from cache_cleanup import normalise, remove_tree
from config import load_config
from models import JobProgress, StartJobRequest
from providers.sd_scripts_base import (
    SAMPLING_PHASE,
    SAVE_DONE_PATTERNS,
    SdScriptsProvider,
    SubprocessRun,
    _find_python,
    _num,
    _parse_native_resolution,
    _toml_bool,
    _toml_str,
)

SUPPORTED_MODELS = [
    {
        "id": "krea2",
        "name": "Krea 2",
        "architecture": "krea2",
        "family": "krea2",
        "train_script": "src/fizgig/families/train.py",
        "cache_script": "src/fizgig/families/cache.py",
        "components": [
            {
                "key": "checkpoint",
                "flag": "dit",
                "label": "Krea 2 RAW DiT",
                "required": True,
            },
            {
                "key": "vae",
                "flag": "vae",
                "label": "Qwen-Image VAE",
                "required": True,
            },
            {
                "key": "qwen",
                "flag": "text_encoder",
                "label": "Qwen3-VL text encoder",
                "required": True,
            },
            {
                # Previews only — training runs fine without it, but with
                # sampling enabled its absence is a validate_request error
                # rather than a run that silently renders nothing.
                "key": "turbo_lora",
                "flag": "turbo_lora",
                "label": "Krea 2 Turbo LoRA (previews)",
                "required": False,
            },
        ],
        # Krea 2 has 28 transformer blocks; cap swap at 26 like the musubi
        # entry. Fizgig's Auto planner usually wants quantisation *instead* of
        # swap (torch.compile refuses under swap), so 0 is the interesting
        # default on 16 GB.
        "max_blocks_to_swap": 26,
        # Faster (send-only) block swap and pinned-RAM swap live in Fizgig's
        # Krea 2 driver only.
        "swap_speedups": True,
        # int8 needs ~19 GB at 1 MP (the family's train_memory), bf16 more.
        "small_card_resident": ("auto", "nf4"),
        "preview": {"speed_lora_required": True},
        "train_defaults": {
            "optimizer": "adamw8bit",
            "lr": 1e-4,
            "resolution": [1024],
        },
    },
    {
        "id": "anima",
        "name": "Anima",
        "architecture": "anima",
        "family": "anima",
        "train_script": "src/fizgig/families/train.py",
        "cache_script": "src/fizgig/families/cache.py",
        # The same split trio Kohya's anima_train_network.py reads.
        "components": [
            {
                "key": "checkpoint",
                "flag": "dit",
                "label": "Anima DiT",
                "required": True,
            },
            {
                "key": "vae",
                "flag": "vae",
                "label": "Qwen-Image VAE",
                "required": True,
            },
            {
                "key": "qwen",
                "flag": "text_encoder",
                "label": "Qwen3 0.6B text encoder",
                "required": True,
            },
            {
                "key": "turbo_lora",
                "flag": "speed_lora",
                "label": "Anima Turbo LoRA (previews)",
                "required": False,
            },
        ],
        # Fizgig's Anima driver has no block swap; at ~9 GB peak in bf16 it
        # never needs one on 16 GB, and Auto plans bf16 there.
        "max_blocks_to_swap": 0,
        "preview": {
            "speed_lora_required": False,
            # Fizgig's CLI leaves the negative empty unless one is sent; its
            # GUI defaults to the model card's, so send that.
            "negative": (
                "worst quality, low quality, score_1, score_2, score_3, "
                "artist name, blurry, jpeg artifacts, chromatic aberration"
            ),
        },
        "train_defaults": {
            "optimizer": "adamw8bit",
            "lr": 1e-4,
            "resolution": [1024],
        },
    },
    {
        "id": "moss-image",
        "name": "MOSS-Image",
        "architecture": "mossimage",
        "family": "moss_image",
        "train_script": "src/fizgig/families/train.py",
        "cache_script": "src/fizgig/families/cache.py",
        "components": [
            {
                "key": "checkpoint",
                "flag": "dit",
                "label": "MOSS-Image Base DiT",
                "required": True,
            },
            {
                "key": "vae",
                "flag": "vae",
                "label": "FLUX.2 VAE",
                "required": True,
            },
            {
                "key": "qwen",
                "flag": "text_encoder",
                "label": "Qwen3.5-9B text encoder",
                "required": True,
            },
            {
                "key": "preview_dit",
                "flag": "preview_checkpoint",
                "label": "MOSS-Image SFT (previews)",
                "required": False,
            },
        ],
        # 42 blocks; the driver streams all but two.
        "max_blocks_to_swap": 40,
        # The bf16 base peaks ~15 GB with its preview; int8 ~10.5, NF4 ~8.5.
        "small_card_resident": ("auto", "int8", "nf4"),
        "preview": {
            "speed_lora_required": False,
            # MOSS's USERGUIDE negative tags, Fizgig's GUI default.
            "negative": "worst quality, bad anatomy, watermark, jpeg artifact",
        },
        # The Clean-end share Fizgig's presets all set: 60% of steps below
        # sigma 0.5 until epoch 7, sliding to 30% by 15, every 2nd epoch after
        # back at 60. Unset, the CLI falls back to the reference's ~11%, which
        # Fizgig measured slower to likeness and jumpier between epochs.
        "family_options": {"lownoise_pct": "60:7:30:15:2"},
        "train_defaults": {
            "optimizer": "adamw8bit",
            "lr": 1e-4,
            "resolution": [1024],
        },
    },
]

# App optimizer values -> Fizgig catalogue names (fizgig/training/optimizers).
# The dotted bitsandbytes spellings are what the form sends for the musubi
# provider; Fizgig catalogues the same classes under bare names. Adafactor was
# deliberately removed from Fizgig's catalogue (it fights the LR machinery),
# so it is absent here and rejected in validate_request.
_OPTIMIZER_MAP = {
    "adamw": "adamw",
    "adamw8bit": "adamw8bit",
    "bitsandbytes.optim.lion8bit": "lion8bit",
    "bitsandbytes.optim.pagedadamw8bit": "pagedadamw8bit",
    "bitsandbytes.optim.ademamix8bit": "ademamix8bit",
}

# transformer_quantization -> --precision. No fp8: upstream dropped it when
# Krea 2 moved onto the family driver.
_PRECISIONS = {
    "auto": "auto",
    "none": "bf16",
    "int8": "int8",
    "nf4": "nf4",
}

_SCHEDULERS = {
    "constant",
    "constant_with_warmup",
    "cosine",
    "cosine_with_restarts",
    "linear",
    "polynomial",
}


def _canonical_optimizer(value: object) -> Optional[str]:
    return _OPTIMIZER_MAP.get(str(value or "").strip().lower())


def _epoch_checkpoints(output_dir: Path, output_name: str) -> list[tuple[int, Path]]:
    """This run's `{output_name}-NNNNNN.safetensors` epoch saves, oldest first."""
    pattern = re.compile(
        re.escape(output_name) + r"-(\d+)\.safetensors", re.IGNORECASE
    )
    checkpoints: list[tuple[int, Path]] = []
    try:
        entries = list(os.scandir(output_dir))
    except OSError:
        return []
    for entry in entries:
        match = pattern.fullmatch(entry.name)
        if match and entry.is_file():
            checkpoints.append((int(match.group(1)), Path(entry.path)))
    checkpoints.sort()
    return checkpoints


def _prune_epoch_checkpoints(
    output_dir: Path, output_name: str, max_keep: int, final_epoch: int = 0
) -> int:
    """Delete this run's oldest intermediate checkpoints beyond `max_keep`.

    Fizgig's only retention machinery is prune_state_dirs (resume-state dirs,
    via --keep_last_n_states) — epoch `.safetensors` saves accumulate forever,
    so the provider enforces the max_saves_to_keep contract the other backends
    honour natively. Candidates are `{output_name}-NNNNNN.safetensors` only
    (train.py's epoch template, matched case-insensitively like the
    supersede machinery); the final `{output_name}.safetensors` never fits
    that shape, and its numbered copy (`final_epoch`, written at run end) is
    excluded, so the final save is exempt. A digit-only suffix keeps a
    sibling run like `demo-v2` out of `demo`'s candidates.

    Nothing is deleted unless the newest checkpoint has actually landed:
    nonzero size, and no smaller than half the largest candidate being
    removed — same-run LoRA saves are near-identical in size, so a short
    newest file is a write still in flight or a failed save, and pruning
    waits for the next chance rather than deleting the only good copies.
    Each unlink is caught individually (a Windows AV scanner holding a
    just-written file must cost a skipped prune, not the run).
    """
    if max_keep <= 0:
        return 0
    checkpoints = [
        (epoch, path)
        for epoch, path in _epoch_checkpoints(output_dir, output_name)
        if epoch != final_epoch
    ]
    if len(checkpoints) <= max_keep:
        return 0

    newest = checkpoints[-1][1]
    try:
        newest_size = newest.stat().st_size
    except OSError:
        return 0
    if newest_size <= 0:
        return 0

    victims = checkpoints[:-max_keep]
    victim_sizes = []
    for _, path in victims:
        try:
            victim_sizes.append(path.stat().st_size)
        except OSError:
            pass
    if victim_sizes and newest_size < max(victim_sizes) * 0.5:
        return 0

    removed = 0
    for _, path in victims:
        try:
            path.unlink()
            removed += 1
            print(f"[fizgig] pruned checkpoint: {path.name}")
        except OSError:
            pass
    return removed


def _find_model(model_id: str) -> Optional[dict]:
    for m in SUPPORTED_MODELS:
        if m["id"] == model_id:
            return m
    return None


# Below this card size, a model's `small_card_resident` precisions are the
# only ones that fit with swap off.
_SMALL_CARD_GB = 20.0

_total_vram_cache: Optional[float] = None


def _gpu_total_vram_gb() -> Optional[float]:
    """Smallest total VRAM across visible NVIDIA GPUs, in GB, or None when
    there is nothing to ask. Read once per process — the card doesn't change
    between launches, and validation runs on every start request."""
    global _total_vram_cache
    if _total_vram_cache is not None:
        return _total_vram_cache
    if shutil.which("nvidia-smi") is None:
        return None
    try:
        out = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    totals: list[float] = []
    for line in out.splitlines():
        try:
            totals.append(float(line.strip()) / 1024.0)
        except ValueError:
            continue
    if not totals:
        return None
    _total_vram_cache = min(totals)
    return _total_vram_cache


class FizgigProvider(SdScriptsProvider):
    """Training provider backed by shootthesound/Fizgig."""

    # train.py: `logger.info(f"Training complete -> {final}")` is the only
    # run-end line — there is no "model saved." here.
    save_done_patterns = SAVE_DONE_PATTERNS + [
        re.compile(r"training complete ->", re.IGNORECASE)
    ]

    # train.py announces nothing before a preview; its first line is the
    # `_preview_vram("preview start")` waypoint, logged unconditionally on
    # CUDA for every render, Sample at Start included. No step number, so
    # the base loop anchors the pause to the step the training bar froze on.
    _PREVIEW_ANNOUNCE = re.compile(r"\[preview-vram\] preview start")
    sample_announce_patterns = [_PREVIEW_ANNOUNCE]

    # Between the announce and the files appearing, the only output is the
    # per-image "sampling" tqdm bar (total = denoise steps) — there are no
    # "prompt:" echoes, so the per-image count comes from that bar restarting.
    sample_bar_counts_images = True

    # image_dataset.py globs images and pairs them with caption files; an
    # image whose composed caption came out empty still trains, captionless.
    no_caption_outcome = "will train without a caption"

    def __init__(self, scripts_path: str):
        super().__init__(scripts_path)
        self._cache_root: Optional[Path] = None
        # Same contract as MusubiProvider._run_cache_dirs — see finish_run.
        self._run_cache_dirs: dict[str, list[tuple[str, Path]]] = {}

    @property
    def cache_root(self) -> Path:
        if self._cache_root is None:
            self._cache_root = load_config().training_dir / "fizgig-cache"
        return self._cache_root

    def _preparing_phase_for(self, lower_line: str) -> Optional[str]:
        # Sample at Start renders its epoch-0 preview before the training bar
        # exists, so the announce lands on the preparing path — label it there
        # too, and the sampler's own tqdm draws the determinate bar under it.
        if self._PREVIEW_ANNOUNCE.search(lower_line):
            return SAMPLING_PHASE
        return super()._preparing_phase_for(lower_line)

    def _scan_epoch_checkpoints(self, request: StartJobRequest) -> dict[str, int]:
        return {
            path.name: epoch
            for epoch, path in _epoch_checkpoints(
                Path(request.output_path), request.output_name
            )
        }

    def _housekeep_checkpoints(self, request: StartJobRequest) -> None:
        max_keep = int(
            request.hyperparameters.get("max_saves_to_keep", 0) or 0
        )
        if max_keep > 0:
            _prune_epoch_checkpoints(
                Path(request.output_path),
                request.output_name,
                max_keep,
                final_epoch=int(request.hyperparameters.get("epochs", 0) or 0),
            )

    # --- Environment / request validation ---

    async def validate_environment(self) -> tuple[bool, Optional[str]]:
        if not self._scripts_path.exists():
            return False, f"Fizgig path does not exist: {self._scripts_path}"

        for model in SUPPORTED_MODELS:
            for key in ("train_script", "cache_script"):
                script = self._scripts_path / model[key]
                if not script.exists():
                    return (
                        False,
                        f"Fizgig checkout at {self._scripts_path} is missing "
                        f"{model[key]} — needed to train {model['name']}. "
                        "Update to a checkout that includes it.",
                    )

        python_exe = Path(_find_python(self._scripts_path))
        if self._scripts_path not in python_exe.parents:
            return (
                False,
                f"Fizgig checkout at {self._scripts_path} has no venv — run "
                "its installer (install_fizgig.bat) first.",
            )

        return True, None

    def validate_request(self, request: StartJobRequest) -> list[str]:
        errors: list[str] = []
        hp = request.hyperparameters

        native = hp.get("native_resolution")
        if native:
            try:
                _parse_native_resolution(native)
            except ValueError as e:
                errors.append(str(e))

        optimizer = hp.get("optimizer", "adamw8bit")
        if _canonical_optimizer(optimizer) is None:
            errors.append(
                f"Fizgig cannot run the '{optimizer}' optimizer — supported: "
                + ", ".join(sorted(set(_OPTIMIZER_MAP.values())))
            )

        scheduler = str(hp.get("scheduler", "constant"))
        if scheduler not in _SCHEDULERS:
            errors.append(
                f"Fizgig has no '{scheduler}' LR scheduler — supported: "
                + ", ".join(sorted(_SCHEDULERS))
            )

        # Fizgig paces everything in epochs: families/train.py has no
        # --max_train_steps / --save_every_n_steps / --sample_every_n_steps.
        if str(hp.get("duration_mode", "steps")) != "epochs":
            errors.append(
                "Fizgig trains in epochs only — switch the run duration to "
                "epochs mode"
            )
        if int(hp.get("save_every_n_steps", 0) or 0) > 0:
            errors.append(
                "Fizgig saves on an epoch cadence only — switch checkpoint "
                "saving to epochs mode"
            )
        if int(hp.get("sample_every_n_steps", 0) or 0) > 0:
            errors.append(
                "Fizgig samples on an epoch cadence only — switch sampling to "
                "epochs mode"
            )

        # train.py raises on any dataset batch_size but 1 (one image a step).
        if int(hp.get("batch_size", 1) or 1) != 1:
            errors.append(
                "Fizgig trains one image at a time — set batch size to 1 and "
                "use gradient accumulation for a larger effective batch"
            )

        network_type = str(hp.get("network_type", "lora") or "lora").lower()
        if network_type not in ("lora", "lokr"):
            errors.append(
                f"Fizgig trains 'lora' or 'lokr' networks (got '{network_type}')"
            )

        model_def = _find_model(request.base_model)
        if model_def is None:
            return errors

        blocks_to_swap = int(hp.get("blocks_to_swap", 0) or 0)
        max_swap = model_def.get("max_blocks_to_swap", 0)
        if blocks_to_swap > max_swap:
            errors.append(
                f"{model_def['name']} supports at most {max_swap} swapped "
                f"blocks (got {blocks_to_swap})"
            )

        quant = str(hp.get("transformer_quantization", "auto") or "auto")
        if quant not in _PRECISIONS:
            errors.append(
                f"Fizgig has no '{quant}' base precision — pick Auto, None "
                "(bf16), int8 or NF4"
            )
        resident_ok = model_def.get("small_card_resident")
        total_vram = _gpu_total_vram_gb() if resident_ok else None
        if (
            total_vram is not None
            and quant in _PRECISIONS
            and quant not in resident_ok
            and total_vram < _SMALL_CARD_GB
            and blocks_to_swap == 0
        ):
            errors.append(
                f"{model_def['name']} in {_PRECISIONS[quant]} does not fit "
                f"resident on a {total_vram:.0f} GB card — pick Auto or NF4 "
                "quantisation, or swap blocks"
            )

        model_paths = hp.get("model_paths") or {}
        for comp in model_def["components"]:
            path = model_paths.get(comp["key"])
            if comp["key"] == "checkpoint" and not path:
                path = hp.get("model_path")
            if not path:
                if comp["required"]:
                    errors.append(
                        f"{model_def['name']} training needs: {comp['label']}"
                    )
                continue
            if not Path(path).exists():
                errors.append(f"{comp['label']} path does not exist: {path}")

        if (
            request.sample_prompts
            and model_def["preview"]["speed_lora_required"]
            and not model_paths.get("turbo_lora")
        ):
            errors.append(
                f"Fizgig renders {model_def['name']} previews with its Turbo "
                "LoRA — set that component, or disable sampling for this run"
            )

        return errors

    # --- Dataset config ---

    async def generate_config(
        self, request: StartJobRequest, config_dir: str, job_id: str
    ) -> str:
        """Write the Fizgig dataset TOML and return its path.

        Fizgig's TOML schema (fizgig/dataset/config.py) is the musubi shape:
        `[general]` + flat `[[datasets]]` with image_directory /
        cache_directory / num_repeats / caption_extension, validated strictly
        with voluptuous — so, as with musubi, the sd-scripts caption
        augmentation keys are dropped with a note rather than written.
        """
        model_def = _find_model(request.base_model)
        if model_def is None:
            raise ValueError(f"Unknown model: {request.base_model}")

        hp = request.hyperparameters
        defaults = model_def["train_defaults"]

        resolution = hp.get("resolution", defaults.get("resolution", [1024]))
        if not isinstance(resolution, list):
            resolution = [int(resolution)]
        max_res = max(resolution) if resolution else 1024

        native = _parse_native_resolution(hp.get("native_resolution"))
        enable_bucket = not native
        effective_resolution = list(native) if native else [max_res]

        dropped = [
            ds.path
            for ds in request.datasets
            if ds.caption_shuffling
            or int(ds.keep_tokens)
            or float(ds.caption_dropout_rate or 0) > 0
            or ds.flip_augment
            or ds.is_regularization
        ]
        if dropped:
            print(
                "[fizgig] Ignoring caption shuffle/keep-tokens/dropout/flip/"
                "regularisation settings — Fizgig's dataset config has no "
                f"such keys. Affected: {', '.join(dropped)}"
            )

        lines: list[str] = []
        lines.append("[general]")
        lines.append('caption_extension = ".txt"')
        if native:
            lines.append(f"resolution = [{native[0]}, {native[1]}]")
        else:
            lines.append(f"resolution = {max_res}")
        lines.append("batch_size = 1")
        lines.append(f"enable_bucket = {_toml_bool(enable_bucket)}")
        if enable_bucket:
            bucket_no_upscale = bool(hp.get("bucket_no_upscale", False))
            lines.append(f"bucket_no_upscale = {_toml_bool(bucket_no_upscale)}")
        lines.append("")

        self._supersede_previous_run(request, job_id)

        caption_extensions = self._compose_captions(request, job_id)

        model_paths = self._component_paths(request, model_def)
        clear_caches = bool(hp.get("clear_caches"))
        used_cache_dirs: list[tuple[str, Path]] = []
        for index, ds in enumerate(request.datasets):
            extension = caption_extensions.get(index)
            cache_dir = self._cache_dir(
                request,
                model_def,
                ds.path,
                effective_resolution,
                enable_bucket,
                model_paths,
                ds.caption_emission if extension else None,
            )
            if clear_caches:
                used_cache_dirs.append((ds.path, cache_dir))
            lines.append("[[datasets]]")
            lines.append(f"image_directory = {_toml_str(ds.path)}")
            lines.append(f"cache_directory = {_toml_str(str(cache_dir))}")
            lines.append(f"num_repeats = {int(ds.num_repeats)}")
            if extension:
                lines.append(f"caption_extension = {_toml_str(extension)}")
            lines.append("")

        config_path = os.path.join(config_dir, f"{request.output_name}.toml")
        with open(config_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

        if used_cache_dirs:
            self._run_cache_dirs[job_id] = used_cache_dirs

        return config_path

    def _cache_dir(
        self,
        request: StartJobRequest,
        model_def: dict,
        dataset_path: str,
        effective_resolution: list[int],
        enable_bucket: bool,
        model_paths: dict,
        caption_emission: Optional[str] = None,
    ) -> Path:
        """Shared cache dir for one dataset folder — musubi's fingerprint
        scheme (see MusubiProvider._cache_dir for the reasoning), under its
        own `fizgig-cache` root because the cache file formats differ."""
        hp = request.hyperparameters
        fingerprint_src = json.dumps(
            {
                "dataset": str(dataset_path),
                "resolution": list(effective_resolution),
                "bucket": enable_bucket,
                "bucket_no_upscale": bool(hp.get("bucket_no_upscale", False)),
                "vae": model_paths.get("vae"),
                "text_encoder": model_paths.get("qwen"),
                "arch": model_def["architecture"],
                "caption_emission": caption_emission,
            },
            sort_keys=True,
        )
        fingerprint = hashlib.sha1(fingerprint_src.encode("utf-8")).hexdigest()[
            :16
        ]
        cache_dir = self.cache_root / model_def["architecture"] / fingerprint
        cache_dir.mkdir(parents=True, exist_ok=True)
        manifest = cache_dir / "cache-manifest.json"
        if not manifest.exists():
            manifest.write_text(fingerprint_src, encoding="utf-8")
        return cache_dir

    # --- Components ---

    def _component_paths(
        self, request: StartJobRequest, model_def: dict
    ) -> dict[str, str]:
        hp = request.hyperparameters
        model_paths = hp.get("model_paths") or {}
        resolved: dict[str, str] = {}
        missing: list[str] = []
        for comp in model_def["components"]:
            path = model_paths.get(comp["key"])
            if comp["key"] == "checkpoint" and not path:
                path = hp.get("model_path")
            if path:
                resolved[comp["key"]] = path
            elif comp["required"]:
                missing.append(comp["label"])
        if missing:
            raise ValueError(
                f"{model_def['name']} training needs: " + ", ".join(missing)
            )
        return resolved

    # --- Pre-training cache phases ---

    async def _pre_train(
        self,
        job_id: str,
        request: StartJobRequest,
        config_path: str,
        gpu_id: int,
        run: SubprocessRun,
    ) -> AsyncGenerator[JobProgress, None]:
        """Latent + text-encoder caching, each as its own subprocess.

        Both stages are the shared family cache script, told the family and
        stage, with the VAE or text encoder as `--model`.
        `--skip_existing` is resolution-aware in Fizgig (the cache filename
        encodes the source size and the content records the bucket, so a
        Target-resolution change re-encodes) — a warm re-run costs seconds.
        Stale-cache sweeping is the scripts' default (no `--keep_cache`).
        """
        model_def = _find_model(request.base_model)
        if model_def is None:
            raise ValueError(f"Unknown model: {request.base_model}")

        paths = self._component_paths(request, model_def)
        python_exe = _find_python(self._scripts_path)
        cwd = str(self._scripts_path)
        env = self._subprocess_env(gpu_id)

        def cache_argv(stage: str, model_path: str) -> list[str]:
            return [
                python_exe,
                "-u",
                str(self._scripts_path / model_def["cache_script"]),
                f"--family={model_def['family']}",
                f"--stage={stage}",
                f"--dataset_config={config_path}",
                f"--model={model_path}",
                "--skip_existing",
            ]

        latent_argv = cache_argv("latents", paths["vae"])
        async for tick in self._run_phase_subprocess(
            job_id, run, latent_argv, cwd, env, "Caching latents"
        ):
            yield tick
        if run.cancelled:
            return

        te_argv = cache_argv("text", paths["qwen"])
        async for tick in self._run_phase_subprocess(
            job_id, run, te_argv, cwd, env, "Caching text-encoder outputs"
        ):
            yield tick

    # --- CLI translation ---

    def _build_cli_args(
        self, request: StartJobRequest, dataset_config: str, config_dir: str
    ) -> list[str]:
        """Translate the generic request into families/train.py flags.

        All flags verified against the checkout's setup_parser. Deliberately
        absent vs the musubi builder: `--mixed_precision`/`--save_precision`
        (bf16 is hardcoded), `--network_module` (implied), step-based
        duration/cadence (epoch-only — enforced in validate_request),
        `--discrete_flow_shift` (each family brings its own timestep
        schedule), `--network_dropout`/`--scale_weight_norms`/`--network_args`
        (no such flags), and `--sdpa`/data-loader flags (Fizgig picks its own
        attention backend and loader setup).
        """
        model_def = _find_model(request.base_model)
        assert model_def is not None  # validated in generate_config
        hp = request.hyperparameters
        defaults = model_def["train_defaults"]

        paths = self._component_paths(request, model_def)

        optimizer = (
            _canonical_optimizer(hp.get("optimizer", "adamw8bit")) or "adamw8bit"
        )

        args: list[str] = [
            f"--family={model_def['family']}",
            f"--dit={paths['checkpoint']}",
            f"--vae={paths['vae']}",
            f"--text_encoder={paths['qwen']}",
            f"--dataset_config={dataset_config}",
            f"--output_dir={request.output_path}",
            f"--output_name={request.output_name}",
            f"--network_dim={int(hp.get('network_dim', 32))}",
            f"--network_alpha={_num(hp.get('network_alpha', 32))}",
            f"--learning_rate={_num(hp.get('lr', defaults.get('lr', 1e-4)))}",
            f"--optimizer_type={optimizer}",
            f"--max_train_epochs={int(hp.get('epochs', 10))}",
            f"--gradient_accumulation_steps={int(hp.get('gradient_accumulation_steps', 1))}",
            f"--max_grad_norm={_num(hp.get('max_grad_norm', 1.0))}",
            # Upstream defaults this to 1, so 0 must be sent to mean "off".
            f"--save_every_n_epochs={int(hp.get('save_every_n_epochs', 0) or 0)}",
        ]

        network_type = str(hp.get("network_type", "lora") or "lora").lower()
        if network_type == "lokr":
            args.append("--network_type=lokr")
            args.append(f"--lokr_factor={int(hp.get('lokr_factor', 8))}")

        for key, value in model_def.get("family_options", {}).items():
            args.append(f"--family_option={key}={value}")

        quant = str(hp.get("transformer_quantization", "auto") or "auto")
        precision = _PRECISIONS.get(quant, "auto")
        args.append(f"--precision={precision}")

        # Under Auto an explicit swap count is honoured as-is, so 0 would pin
        # "no swap" even when the plan needs it; -1 lets the planner choose.
        blocks_to_swap = int(hp.get("blocks_to_swap", 0) or 0)
        if blocks_to_swap > 0:
            args.append(f"--blocks_to_swap={blocks_to_swap}")
        elif precision == "auto":
            args.append("--blocks_to_swap=-1")
        # Krea 2 driver only; the trainer stands it down itself (with a log
        # line) under NF4, fine-tunes, or fewer than 4 swapped blocks.
        if hp.get("send_only_swap") and model_def.get("swap_speedups"):
            args.append("--send_only_swap")

        scheduler = str(hp.get("scheduler", "constant"))
        args.append(f"--lr_scheduler={scheduler}")
        # Fizgig's factory accepts warmup with any schedule, but a warmup on
        # `constant` is the sd-scripts crash case the form's gating was built
        # around — keep the same rule so saved configs behave identically.
        warmup = int(hp.get("warmup_steps", 0) or 0)
        if warmup > 0 and scheduler != "constant":
            args.append(f"--lr_warmup_steps={warmup}")
        if scheduler == "cosine_with_restarts":
            args.append(
                f"--lr_scheduler_num_cycles={int(hp.get('num_restarts', 1))}"
            )

        # Weight decay / user extras ride --optimizer_args as "key=value"
        # tokens (fizgig/training/optimizers.parse_optimizer_args — same
        # grammar as sd-scripts, space-separated).
        optimizer_args: list[str] = []
        if float(hp.get("weight_decay", 0) or 0) > 0:
            optimizer_args.append(f"weight_decay={_num(hp['weight_decay'])}")
        user_raw = str(hp.get("optimizer_args", "") or "").strip()
        if user_raw:
            user_tokens = user_raw.split()
            user_keys = {t.split("=", 1)[0] for t in user_tokens}
            optimizer_args = [
                t for t in optimizer_args if t.split("=", 1)[0] not in user_keys
            ]
            optimizer_args.extend(user_tokens)
        if optimizer_args:
            # One flag, one value: train.py takes the pairs as a single
            # space-separated string, not argparse nargs.
            args.append("--optimizer_args=" + " ".join(optimizer_args))

        seed = int(hp.get("seed", -1))
        if seed >= 0:
            args.append(f"--seed={seed}")

        if hp.get("save_state", False):
            args.append("--save_state")
            args.append("--save_state_on_train_end")
            max_keep = int(hp.get("max_saves_to_keep", 0) or 0)
            if max_keep > 0:
                args.append(f"--keep_last_n_states={max_keep}")
        if hp.get("resume_state"):
            args.append(f"--resume={hp['resume_state']}")

        if request.sample_prompts:
            args.extend(self._sample_args(request, config_dir, paths, model_def))

        return args

    def _sample_args(
        self,
        request: StartJobRequest,
        config_dir: str,
        paths: dict,
        model_def: dict,
    ) -> list[str]:
        """Prompt file + preview flags, per the model's preview recipe.

        Fizgig prompt files are one plain prompt per line — no sd-scripts
        `--w/--h/--s` inline flags. Size is global, so the first prompt's
        resolved size applies to every preview.

        Krea 2 (speed LoRA required): step count is forwarded (the form
        defaults it to 8, Fizgig's own Turbo default); CFG stays on Fizgig's
        default (off) — the form's guidanceScale describes RAW-model CFG, so
        that field is hidden there rather than sent.

        Anima and MOSS-Image: with no Turbo LoRA, the form's steps and CFG
        plus the card's negative (MOSS renders them on SFT when that file is
        set — a preview checkpoint takes the steps/CFG it's given). With one, its own step count, and CFG pinned to 1 — Fizgig
        otherwise fills CFG from the family's full-quality default (4.5) and
        would run the CFG-free Turbo with guidance.
        """
        hp = request.hyperparameters

        prompt_file = os.path.join(
            config_dir, f"{request.output_name}.sample-prompts.txt"
        )
        with open(prompt_file, "w", encoding="utf-8") as f:
            f.write("\n".join(request.sample_prompts))

        width, height = request.sample_size_at(0, 1024, 1024)
        args = [
            f"--sample_prompts={prompt_file}",
            f"--sample_width={width}",
            f"--sample_height={height}",
        ]
        preview = model_def["preview"]
        turbo = paths.get("turbo_lora")
        if turbo:
            args.append(f"--speed_lora={turbo}")
        if paths.get("preview_dit"):
            args.append(f"--preview_checkpoint={paths['preview_dit']}")
        sample_steps = int(hp.get("sample_steps", 0) or 0)
        if preview["speed_lora_required"]:
            if sample_steps > 0:
                args.append(f"--sample_steps={sample_steps}")
        elif turbo:
            args.append("--sample_cfg_scale=1")
        else:
            if sample_steps > 0:
                args.append(f"--sample_steps={sample_steps}")
            guidance = float(hp.get("guidance_scale", 0) or 0)
            if guidance > 0:
                args.append(f"--sample_cfg_scale={_num(guidance)}")
            if guidance != 1 and preview.get("negative"):
                args.append(f"--sample_negative={preview['negative']}")
        sample_every_epochs = int(hp.get("sample_every_n_epochs", 0) or 0)
        if sample_every_epochs > 0:
            args.append(f"--sample_every_n_epochs={sample_every_epochs}")
        if hp.get("sample_first_step"):
            args.append("--sample_at_first")
        seed = int(hp.get("seed", -1))
        if seed >= 0:
            args.append(f"--sample_seed={seed}")
        return args

    def _train_command(
        self, request: StartJobRequest, config_path: str
    ) -> tuple[str, str, list[str], str]:
        model_def = _find_model(request.base_model)
        if model_def is None:
            raise ValueError(f"Unknown model: {request.base_model}")

        python_exe = _find_python(self._scripts_path)
        script = str(self._scripts_path / model_def["train_script"])
        config_dir = os.path.dirname(config_path)
        cli_args = self._build_cli_args(request, config_path, config_dir)
        return python_exe, script, cli_args, str(self._scripts_path)

    def _train_env(self, request: StartJobRequest) -> dict[str, str]:
        # Always explicit: unset, the trainer falls back to the Fizgig GUI's
        # own prefs.json tick, so a setting made there would silently apply.
        model_def = _find_model(request.base_model)
        pin = bool(
            request.hyperparameters.get("pin_swap_memory")
            and model_def
            and model_def.get("swap_speedups")
        )
        return {"FIZGIG_PIN_SWAP": "1" if pin else "0"}

    async def _spawn_accelerate(
        self,
        python_exe: str,
        script: str,
        cli_args: list[str],
        cwd: str,
        mixed_precision: str,
        gpu_id: int,
        extra_env: Optional[dict[str, str]] = None,
    ) -> asyncio.subprocess.Process:
        """Fizgig scripts are plain python — no accelerate in its venv, and
        the trainer manages device placement itself (bf16 throughout, so
        `mixed_precision` has nothing to configure)."""
        return await asyncio.create_subprocess_exec(
            python_exe,
            "-u",
            script,
            *cli_args,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self._subprocess_env(gpu_id, extra_env),
        )

    def get_supported_models(self) -> list[dict]:
        return [
            {"id": m["id"], "name": m["name"], "architecture": m["architecture"]}
            for m in SUPPORTED_MODELS
        ]

    def finish_run(
        self,
        request: StartJobRequest,
        job_id: str,
        clear_caches: bool,
        busy_folders: set[str],
    ) -> int:
        recorded = self._run_cache_dirs.pop(job_id, [])
        if not clear_caches:
            return 0
        removed = 0
        for dataset_path, cache_dir in recorded:
            if normalise(dataset_path) in busy_folders:
                continue
            removed += remove_tree(cache_dir)
        return removed
