import {
  getModelById,
  MODEL_DEFINITIONS,
  type TrainingDefaults,
} from '@/app/services/training/models';
import { DEFAULT_SAMPLE_ASPECT } from '@/app/services/training/sample-sizes';
import type { TrainingProvider } from '@/app/services/training/types';

import type { FolderAugmentation, FormState } from './types';

export function defaultFolderAugmentation(
  defaults: TrainingDefaults,
): FolderAugmentation {
  return {
    captionShuffling: defaults.captionShuffling,
    captionDropoutRate: defaults.captionDropoutRate,
    keepTokens: defaults.keepTokens,
    flipAugment: defaults.flipAugment,
    flipVAugment: defaults.flipVAugment,
    loraWeight: defaults.loraWeight,
    isRegularization: defaults.isRegularization,
  };
}

export function defaultsToFormState(
  defaults: TrainingDefaults,
  modelId: string,
): FormState {
  const model = getModelById(modelId);
  return {
    modelId,
    selectedProvider: model?.providers[0] ?? 'ai-toolkit',
    modelPaths: {},
    outputName: '',
    datasets: [],
    extraFolders: [],
    durationMode: 'epochs',
    epochs: defaults.epochs,
    steps: defaults.steps,
    learningRate: defaults.learningRate,
    optimizer: defaults.optimizer,
    scheduler: defaults.scheduler,
    warmupSteps: defaults.warmupSteps,
    numRestarts: defaults.numRestarts,
    weightDecay: defaults.weightDecay,
    maxGradNorm: defaults.maxGradNorm,
    trainTextEncoder: defaults.trainTextEncoder,
    backboneLR: defaults.backboneLR,
    textEncoderLR: defaults.textEncoderLR,
    ema: defaults.ema,
    lossType: defaults.lossType,
    timestepType: defaults.timestepType,
    timestepBias: defaults.timestepBias,
    discreteFlowShift: defaults.discreteFlowShift,
    minSnrGamma: defaults.minSnrGamma,
    noiseOffset: defaults.noiseOffset,
    emaDecay: defaults.emaDecay,
    networkType: 'lora',
    networkDim: defaults.networkDim,
    networkAlpha: defaults.networkAlpha,
    networkDimAlphaLinked: defaults.networkDim === defaults.networkAlpha,
    networkDropout: defaults.networkDropout,
    scaleWeightNorms: defaults.scaleWeightNorms,
    batchSize: defaults.batchSize,
    resolution: defaults.resolution,
    mixedPrecision: defaults.mixedPrecision,
    transformerQuantization: defaults.transformerQuantization,
    textEncoderQuantization: defaults.textEncoderQuantization,
    cacheTextEmbeddings: defaults.cacheTextEmbeddings,
    unloadTextEncoder: defaults.unloadTextEncoder,
    gradientAccumulationSteps: defaults.gradientAccumulationSteps,
    gradientCheckpointing: defaults.gradientCheckpointing,
    cacheLatents: defaults.cacheLatents,
    clearCaches: defaults.clearCaches,
    bucketResoSteps: defaults.bucketResoSteps,
    bucketNoUpscale: defaults.bucketNoUpscale,
    nativeResolution: defaults.nativeResolution,
    samplingEnabled: false,
    samplePrompts: [''],
    samplePromptSizes: [DEFAULT_SAMPLE_ASPECT],
    // Epochs by default, matching saveMode — the two cadences read as a pair.
    sampleMode: 'epochs',
    sampleEveryEpochs: 1,
    sampleEverySteps: defaults.sampleEvery,
    // On by default: ai-toolkit's own default is to take the baseline sample,
    // and it's the only reference point for judging whether later samples
    // moved at all.
    sampleFirstStep: true,
    sampleSteps: defaults.sampleSteps,
    seed: defaults.seed,
    guidanceScale: defaults.guidanceScale,
    sampleSampler: defaults.sampleSampler,
    saveEnabled: false,
    saveMode: 'epochs',
    saveEveryEpochs: defaults.saveEvery,
    saveEverySteps: 250,
    saveFormat: defaults.saveFormat,
    maxSavesToKeep: defaults.maxSavesToKeep,
    saveState: false,
    resumeState: '',
    networkArgs: defaults.networkArgs,
    optimizerArgs: defaults.optimizerArgs,
    blocksToSwap: defaults.blocksToSwap,
    sendOnlySwap: defaults.sendOnlySwap,
    pinSwapMemory: defaults.pinSwapMemory,
    lokrFactor: defaults.lokrFactor,
    contentOrStyle: defaults.contentOrStyle,
    diffOutputPreservation: defaults.diffOutputPreservation,
    diffOutputPreservationMultiplier: defaults.diffOutputPreservationMultiplier,
    diffOutputPreservationClass: defaults.diffOutputPreservationClass,
    layerTargeting: defaults.layerTargeting,
    lowVram: defaults.lowVram,
    layerOffloadPercent: defaults.layerOffloadPercent,
  };
}

export function getDefaults(modelId: string): TrainingDefaults {
  const model = getModelById(modelId);
  return model?.defaults ?? MODEL_DEFINITIONS[0].defaults;
}

/**
 * The model's defaults with the chosen backend's overrides applied — what
 * "default" means once a provider is selected (see
 * {@link import('@/app/services/training/models').ModelDefinition.providerDefaults}).
 * This is the reference the form's modified-badges, resets, and pristine
 * comparisons should use; bare {@link getDefaults} remains for
 * provider-agnostic fallbacks (folder augments, single-field coercions).
 */
export function getProviderDefaults(
  modelId: string,
  provider: TrainingProvider,
): TrainingDefaults {
  const model = getModelById(modelId);
  const base = model?.defaults ?? MODEL_DEFINITIONS[0].defaults;
  const overrides = model?.providerDefaults?.[provider];
  return overrides ? { ...base, ...overrides } : base;
}

export function initialFormState(): FormState {
  const initialModel = MODEL_DEFINITIONS[0];
  return defaultsToFormState(initialModel.defaults, initialModel.id);
}
