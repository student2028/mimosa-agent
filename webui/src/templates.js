/**
 * Agent templates and presets — Pure data module.
 *
 * Contains avatar categories, avatar presets, template categories,
 * and agent template definitions. Zero runtime dependencies.
 */

export const MODEL_STORAGE_KEY = "standalone:selected-model";
export const CHAT_HISTORY_KEY = "standalone:chat-history";

export const AGENT_AVATAR_CATEGORIES = [
  { id: "symbols", label: "Symbols" },
  { id: "flowers", label: "Flowers" },
  { id: "plants", label: "Plants" },
  { id: "animals", label: "Animals" },
];

export const AGENT_AVATAR_PRESETS = [
  { value: "🤖", label: "Bot", category: "symbols" },
  { value: "🧠", label: "Mind", category: "symbols" },
  { value: "🛡️", label: "Shield", category: "symbols" },
  { value: "🧪", label: "Lab", category: "symbols" },
  { value: "🧭", label: "Compass", category: "symbols" },
  { value: "🧰", label: "Toolkit", category: "symbols" },
  { value: "🔍", label: "Search", category: "symbols" },
  { value: "📐", label: "Design", category: "symbols" },
  { value: "📝", label: "Notes", category: "symbols" },
  { value: "🛰️", label: "Orbit", category: "symbols" },
  { value: "⚙️", label: "Gear", category: "symbols" },
  { value: "📊", label: "Chart", category: "symbols" },
  { value: "🌹", label: "Rose", category: "flowers" },
  { value: "🌸", label: "Sakura", category: "flowers" },
  { value: "🌺", label: "Morning Glory", category: "flowers" },
  { value: "🌻", label: "Sunflower", category: "flowers" },
  { value: "🌷", label: "Tulip", category: "flowers" },
  { value: "🪻", label: "Lavender", category: "flowers" },
  { value: "🌼", label: "Daisy", category: "flowers" },
  { value: "🪷", label: "Lotus", category: "flowers" },
  { value: "⭐", label: "Starflower", category: "flowers" },
  { value: "🌱", label: "Sprout", category: "plants" },
  { value: "🪴", label: "Potted", category: "plants" },
  { value: "🌿", label: "Herb", category: "plants" },
  { value: "☘️", label: "Clover", category: "plants" },
  { value: "🍀", label: "Lucky", category: "plants" },
  { value: "🍃", label: "Leaf", category: "plants" },
  { value: "🌲", label: "Pine", category: "plants" },
  { value: "🌵", label: "Cactus", category: "plants" },
  { value: "🌳", label: "Hu Yang", category: "plants" },
  { value: "🎋", label: "Willow", category: "plants" },
  { value: "🍑", label: "Peach Tree", category: "plants" },
  { value: "🟠", label: "Persimmon", category: "plants" },
  { value: "🦊", label: "Fox", category: "animals" },
  { value: "🦉", label: "Owl", category: "animals" },
  { value: "🐈", label: "Cat", category: "animals" },
  { value: "🐅", label: "Tiger", category: "animals" },
  { value: "🦁", label: "Lion", category: "animals" },
  { value: "🐘", label: "Elephant", category: "animals" },
  { value: "🦋", label: "Butterfly", category: "animals" },
  { value: "🐬", label: "Dolphin", category: "animals" },
];

export const AGENT_TEMPLATE_CATEGORIES = [
  { id: "role", label: "Roles" },
  { id: "scientist", label: "Scientists" },
  { id: "philosopher", label: "Philosophers" },
  { id: "chinese", label: "Chinese Thinkers" },
];

export const AGENT_TEMPLATE_CATEGORY_BY_ID = {
  architect: "role", reviewer: "role", researcher: "role",
  implementer: "role", pm: "role",
  einstein: "scientist", newton: "scientist", schrodinger: "scientist",
  curie: "scientist", darwin: "scientist", turing: "scientist", feynman: "scientist",
  schopenhauer: "philosopher", nietzsche: "philosopher", socrates: "philosopher",
  aristotle: "philosopher", kant: "philosopher",
  zhuangzi: "chinese", hanfeizi: "chinese", mozi: "chinese",
  libai: "chinese", wangyangming: "chinese", zhugeliang: "chinese",
};
