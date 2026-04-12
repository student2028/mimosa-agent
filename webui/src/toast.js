/**
 * Toast notification utility.
 *
 * Provides a simple showToast(text, duration) function that displays
 * a brief notification message at the bottom of the screen.
 *
 * @module toast
 */

/**
 * Show a temporary toast notification.
 * @param {string} text - Message to display
 * @param {number} [duration=2000] - Duration in ms before auto-dismiss
 */
export function showToast(text, duration = 2000) {
  const toast = document.createElement("div");
  toast.className = "copy-toast";
  toast.textContent = text;
  document.body.appendChild(toast);
  requestAnimationFrame(() => toast.classList.add("show"));
  setTimeout(() => {
    toast.classList.remove("show");
    setTimeout(() => toast.remove(), 300);
  }, duration);
}
