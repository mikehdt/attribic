/**
 * Provider-capability model for the training form. Replaces per-field
 * `providers: [...]` allowlists (and scattered `provider === 'kohya'`
 * branches) with named capabilities, so a third sd-scripts-lineage backend
 * (e.g. musubi-tuner) only needs to be added to {@link PROVIDER_CAPABILITIES}
 * rather than touched in ~25 places.
 */

import type { TrainingProvider } from './types';

/**
 * One member per distinct thing the UI gates on — a field, a group of fields
 * that always show/hide together, or a literal branch elsewhere in the form
 * (vertical-flip augmentation, the final-save exemption in checkpoint
 * pruning, the bucket/native-resolution dataset-shape preview).
 */
export type ProviderCapability =
  | 'lrSchedulerControls' // scheduler, warmupSteps, numRestarts
  | 'lrWarmupAnySchedule' // warmup composes with a decaying scheduler
  | 'optimizerExtraArgs' // weightDecay, optimizerArgs
  | 'networkExtraArgs' // networkArgs
  | 'scaleWeightNorms'
  | 'ddpmNoiseControls' // minSnrGamma, noiseOffset
  | 'discreteFlowShift'
  | 'latentCacheToggle' // cacheLatents
  | 'bucketControls' // bucketResoSteps, bucketNoUpscale
  | 'nativeResolution'
  | 'gradientCheckpointingToggle'
  | 'blockSwap' // blocksToSwap
  | 'blockSwapSpeedups' // sendOnlySwap, pinSwapMemory
  | 'saveFormat'
  | 'verticalFlip'
  | 'finalSaveExempt'
  | 'datasetShapePreview'
  | 'ema' // ema, emaDecay
  | 'lossType'
  | 'timestepBias'
  | 'backboneLr'
  | 'quantization' // transformerQuantization, textEncoderQuantization
  | 'teCacheToggle' // cacheTextEmbeddings
  | 'unloadTextEncoder'
  | 'networkTypeSelect' // networkType
  | 'lokr' // lokrFactor
  | 'layerTargeting'
  | 'dop' // diffOutputPreservation, ...Multiplier, ...Class
  | 'contentOrStyle'
  | 'lowVram'
  | 'layerOffloading' // layerOffloadPercent
  | 'firstStepSample' // sampleFirstStep
  | 'sampleGuidance' // guidanceScale
  | 'stepsPacing'
  | 'batching' // batchSize
  | 'timestepType'
  | 'networkDropout'; // steps duration mode + step-cadence save/sample units

/**
 * Capabilities shared by every sd-scripts-lineage backend (kohya today,
 * musubi-tuner or similar later). A new backend in this family starts from
 * this set plus whichever of its own extras it actually has.
 */
const SD_SCRIPTS_FAMILY: readonly ProviderCapability[] = [
  'lrSchedulerControls',
  'lrWarmupAnySchedule',
  'optimizerExtraArgs',
  'networkExtraArgs',
  'scaleWeightNorms',
  'discreteFlowShift',
  'bucketControls',
  'nativeResolution',
  'gradientCheckpointingToggle',
  'saveFormat',
  'finalSaveExempt',
  'datasetShapePreview',
  'sampleGuidance',
  'stepsPacing',
  'batching',
  'timestepType',
  'networkDropout',
];

/**
 * Every capability that exists — used to give `mock` the full set. Written as
 * a Record so the compiler rejects a union member missing from this list.
 */
const CAPABILITY_SET: Record<ProviderCapability, true> = {
  lrSchedulerControls: true,
  lrWarmupAnySchedule: true,
  optimizerExtraArgs: true,
  networkExtraArgs: true,
  scaleWeightNorms: true,
  ddpmNoiseControls: true,
  discreteFlowShift: true,
  latentCacheToggle: true,
  bucketControls: true,
  nativeResolution: true,
  gradientCheckpointingToggle: true,
  blockSwap: true,
  blockSwapSpeedups: true,
  saveFormat: true,
  verticalFlip: true,
  finalSaveExempt: true,
  datasetShapePreview: true,
  ema: true,
  lossType: true,
  timestepBias: true,
  backboneLr: true,
  quantization: true,
  teCacheToggle: true,
  unloadTextEncoder: true,
  networkTypeSelect: true,
  lokr: true,
  layerTargeting: true,
  dop: true,
  contentOrStyle: true,
  lowVram: true,
  layerOffloading: true,
  firstStepSample: true,
  sampleGuidance: true,
  stepsPacing: true,
  batching: true,
  timestepType: true,
  networkDropout: true,
};

const ALL_CAPABILITIES = Object.keys(CAPABILITY_SET) as ProviderCapability[];

const PROVIDER_CAPABILITIES: Record<
  TrainingProvider,
  ReadonlySet<ProviderCapability>
> = {
  // `quantization` arrived with the Flux.1 models (--fp8_base/--fp8_base_unet)
  // — the older kohya models (SDXL family, Anima) hide those fields per-model,
  // so they see no change.
  kohya: new Set([
    ...SD_SCRIPTS_FAMILY,
    'ddpmNoiseControls',
    'latentCacheToggle',
    'blockSwap',
    'quantization',
  ]),
  // Musubi shares the sd-scripts family set, plus block swap and runtime fp8
  // quantisation. Deliberately absent: ddpmNoiseControls (every musubi arch is
  // flow-matching), latentCacheToggle (caching is mandatory and external),
  // verticalFlip (no such augmentation).
  musubi: new Set([...SD_SCRIPTS_FAMILY, 'blockSwap', 'quantization']),
  // Fizgig (experimental: Krea 2, Anima) speaks the sd-scripts grammar but is
  // its own trainer, so it starts from an explicit list rather than the
  // family set. Deliberately absent vs musubi: saveFormat (bf16 hardcoded),
  // gradientCheckpointingToggle (always on), scaleWeightNorms /
  // networkExtraArgs (no such flags), discreteFlowShift (each family brings
  // its own timestep schedule). sampleGuidance is offered for Anima's
  // full-quality previews; Krea 2 hides it per-model (its previews render
  // through the CFG-free Turbo LoRA). Present beyond musubi: networkTypeSelect
  // + lokr (native LoKR), firstStepSample (--sample_at_first), and the
  // quantization capability covers its own Auto/int8/NF4 base values. Also
  // absent: stepsPacing — families/train.py has no --max_train_steps and no
  // step-cadence save/sample flags, so every pacing control is epoch-only
  // (the sidecar rejects steps-mode requests at launch as the backstop).
  // timestepType / networkDropout likewise: families/train.py has no
  // --timestep_sampling or --network_dropout (each family brings its own
  // timestep schedule). No batching either: train.py raises on any dataset
  // batch_size but 1 — gradient accumulation is its larger-batch route.
  fizgig: new Set([
    'lrSchedulerControls',
    'lrWarmupAnySchedule',
    'optimizerExtraArgs',
    'bucketControls',
    'nativeResolution',
    'finalSaveExempt',
    'datasetShapePreview',
    'blockSwap',
    // Krea 2 driver only — other fizgig models hide the fields per-model.
    'blockSwapSpeedups',
    'quantization',
    'networkTypeSelect',
    'lokr',
    'firstStepSample',
    'sampleGuidance',
  ]),
  'ai-toolkit': new Set([
    // `train.lr_scheduler` has always existed (toolkit/scheduler.py) — neither
    // we nor ai-toolkit's own UI ever set it, so every run silently took the
    // 'constant' default. Deliberately WITHOUT `lrWarmupAnySchedule`: it
    // builds torch schedulers directly rather than diffusers'
    // `get_*_schedule_with_warmup`, and only its `constant_with_warmup` branch
    // has anywhere to put a warmup count.
    'lrSchedulerControls',
    // SaveConfig.dtype takes the same fp16/bf16/fp32 spellings the form
    // sends; the provider passed a hardcoded float16 until 2026-08-17.
    'saveFormat',
    'ema',
    'lossType',
    'timestepBias',
    'backboneLr',
    'quantization',
    'teCacheToggle',
    'unloadTextEncoder',
    'networkTypeSelect',
    'lokr',
    'layerTargeting',
    'dop',
    'contentOrStyle',
    'lowVram',
    // RamTorch-style CPU streaming of transformer layers — the blockSwap
    // analogue for this backend. Models whose loaders don't attach the
    // MemoryManager just ignore the config keys, so it's offered globally.
    'layerOffloading',
    'verticalFlip',
    // `train.skip_first_sample` — the baseline sample ai-toolkit takes before
    // step 1. sd-scripts has no equivalent: kohya/musubi only sample on their
    // cadence, so there's nothing for the toggle to control there.
    'firstStepSample',
    'sampleGuidance',
    // Steps-native: the provider converts epoch-mode durations/cadences to
    // steps, so both units are offered.
    'stepsPacing',
    'batching',
    'timestepType',
    'networkDropout',
  ]),
  // Mock is a fake backend for UI testing, so it shows every field/branch
  // regardless of which real provider(s) support it. Derived from the full
  // list so a newly added capability can't be forgotten here.
  mock: new Set(ALL_CAPABILITIES),
};

export function hasCapability(
  provider: TrainingProvider,
  capability: ProviderCapability,
): boolean {
  return PROVIDER_CAPABILITIES[provider].has(capability);
}
