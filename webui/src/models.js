/**
 * Model picker utility functions.
 *
 * Pure helper functions for model metadata — no DOM dependency.
 * DOM-dependent model rendering remains in app.js.
 *
 * @module models
 */

import { MODEL_STORAGE_KEY } from "./templates.js";

/**
 * Get the stored model ID from localStorage.
 * @returns {string}
 */
export function getStoredModel() {
  try {
    return localStorage.getItem(MODEL_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

/**
 * Persist the selected model ID to localStorage.
 * @param {string} modelId
 */
export function storeSelectedModel(modelId) {
  try {
    if (modelId) {
      localStorage.setItem(MODEL_STORAGE_KEY, modelId);
    } else {
      localStorage.removeItem(MODEL_STORAGE_KEY);
    }
  } catch { }
}

/**
 * Get model display name from model metadata object.
 * @param {Object|null} model
 * @returns {string}
 */
export function getModelDisplayName(model) {
  return model?.label || model?.name || model?.id || "No model";
}

/**
 * Get secondary metadata string for a model (provider · family).
 * @param {Object|null} model
 * @returns {string}
 */
export function getModelSecondaryMeta(model) {
  if (!model) {
    return "Select a model";
  }
  const parts = [model.provider, model.family].filter(Boolean);
  return parts.join(" · ") || "BYOK Model";
}

/**
 * Get model credit multiplier, defaulting to Infinity.
 * @param {Object} model
 * @returns {number}
 */
export function getModelMultiplier(model) {
  const value = Number(model.credit_multiplier ?? model.creditMultiplier);
  return Number.isFinite(value) ? value : Number.POSITIVE_INFINITY;
}
