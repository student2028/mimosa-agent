// ─── ES Module Imports (Phase 3: frontend modularization) ───
import { getAuthToken, apiFetch, apiEventSourceURL, invalidateAuthToken, setCachedAuthToken } from './src/auth.js';
import { renderMarkdown } from './src/markdown.js';
import {
  MODEL_STORAGE_KEY, CHAT_HISTORY_KEY,
  AGENT_AVATAR_CATEGORIES, AGENT_AVATAR_PRESETS,
  AGENT_TEMPLATE_CATEGORIES, AGENT_TEMPLATE_CATEGORY_BY_ID,
} from './src/templates.js';
import { showToast } from './src/toast.js';
import { getStoredModel, storeSelectedModel, getModelDisplayName, getModelSecondaryMeta, getModelMultiplier } from './src/models.js';
import {
  buildMessagesFromTrajectoryPayload,
  findNearestUserMessageIndex,
  generateChatId,
  normalizeStoredAttachment,
  normalizeStoredMessage,
  normalizeStoredChat,
  shouldPreferRecoveredMessages,
} from './src/chat-history.js?v=recovery-ui-2';
import {
  buildApiContentForMessage,
  buildReplayRequestForUserMessage,
  getVoiceDurationSeconds,
  normalizeVoiceAudioContent,
} from './src/chat-replay.mjs?v=voice-replay-1';

// ─── Configure marked.js for markdown rendering ───
// NOTE: Markdown config moved to src/markdown.js. The import above
// initializes marked.js. The legacy code below is kept temporarily
// for any edge cases but will be removed in a future cleanup.
// [MOVED to src/markdown.js]

// [MOVED to src/auth.js]

const state = {
  messages: [],
  models: [],
  skills: [],
  isStreaming: false,
  abortController: null,
  cascadeId: null,
  cancelingCascade: false,
  messageQueue: [],
  config: {
    rules: "",
    mcp: { mcpServers: {} },
  },
  // Chat history
  chatHistory: [],
  currentChatId: null,
  showAllChats: false,
  agentProfiles: [],
  editingAgentProfileId: null,
  selectedAgentId: "",
  selectedAgentAvatar: "🤖",
  selectedAgentTemplateId: null,
  activeAgentTemplateCategory: "role",
  activeAgentAvatarCategory: "symbols",
  // File attachments pending send
  attachments: [],
  // Workdir
  workdir: "",
  workdirBrowsePath: "",
  artifactsMode: false,
};

const elements = {
  chatMessages: document.querySelector("#chat-messages"),
  composerForm: document.querySelector("#composer-form"),
  promptInput: document.querySelector("#prompt-input"),
  sendButton: document.querySelector("#send-button"),
  stopButton: document.querySelector("#stop-button"),
  newChatButton: document.querySelector("#new-chat-button"),
  newAgentButton: document.querySelector("#new-agent-button"),
  manageAgentsButton: document.querySelector("#manage-agents-button"),
  healthIndicator: document.querySelector("#health-indicator"),
  healthText: document.querySelector("#health-text"),
  modelSelect: document.querySelector("#model-select"),
  activeModelChip: document.querySelector("#active-model-chip"),
  chatActiveModel: document.querySelector("#chat-active-model"),
  composerActiveModel: document.querySelector("#composer-active-model"),
  cascadeIdText: document.querySelector("#cascade-id-text"),
  streamingBadge: document.querySelector("#streaming-badge"),
  messageTemplate: document.querySelector("#message-template"),
  apiKeyInput: document.querySelector("#api-key-input"),
  rulesInput: document.querySelector("#rules-input"),
  mcpInput: document.querySelector("#mcp-input"),
  mcpStatus: document.querySelector("#mcp-status"),
  saveSettingsButton: document.querySelector("#save-settings-button"),
  refreshSkillsButton: document.querySelector("#refresh-skills-button"),
  skillSelect: document.querySelector("#skill-select"),
  skillEditorModal: document.querySelector("#skill-editor-modal"),
  skillModalTitle: document.querySelector("#skill-modal-title"),
  closeSkillModalButton: document.querySelector("#close-skill-modal"),
  cancelSkillButton: document.querySelector("#cancel-skill-button"),
  skillNameInput: document.querySelector("#skill-name-input"),
  skillContentInput: document.querySelector("#skill-content-input"),
  saveSkillButton: document.querySelector("#save-skill-button"),
  deleteSkillButton: document.querySelector("#delete-skill-button"),
  createSkillButton: document.querySelector("#create-skill-button"),
  settingsPanel: document.querySelector("#settings-panel"),
  settingsToggleButton: document.querySelector("#settings-toggle-button"),
  closeSettingsButton: document.querySelector("#close-settings-button"),
  // Env tab elements
  envInput: document.querySelector("#env-input"),
  saveEnvButton: document.querySelector("#save-env-button"),
  reloadEnvButton: document.querySelector("#reload-env-button"),
  envStatus: document.querySelector("#env-status"),
  expandEnvButton: document.querySelector("#expand-env-button"),
  // Env modal elements
  envEditorModal: document.querySelector("#env-editor-modal"),
  envModalInput: document.querySelector("#env-modal-input"),
  envModalStatus: document.querySelector("#env-modal-status"),
  closeEnvModal: document.querySelector("#close-env-modal"),
  cancelEnvModal: document.querySelector("#cancel-env-modal"),
  saveEnvModal: document.querySelector("#save-env-modal"),
  reloadEnvModalButton: document.querySelector("#reload-env-modal-button"),
  // Model dropdown elements
  modelPickerTrigger: document.querySelector("#model-picker-trigger"),
  modelPickerLabel: document.querySelector("#model-picker-label"),
  modelDropdown: document.querySelector("#model-dropdown"),
  modelDropdownList: document.querySelector("#model-dropdown-list"),
  modelSearchInput: document.querySelector("#model-search-input"),
  // Agent picker elements
  agentPickerTrigger: document.querySelector("#agent-picker-trigger"),
  agentPickerLabel: document.querySelector("#agent-picker-label"),
  agentDropdown: document.querySelector("#agent-dropdown"),
  agentDropdownList: document.querySelector("#agent-dropdown-list"),
  agentSearchInput: document.querySelector("#agent-search-input"),
  agentSelect: document.querySelector("#agent-select"),
  chatHistoryList: document.querySelector("#chat-history-list"),
  attachButton: document.querySelector("#attach-button"),
  fileInput: document.querySelector("#file-input"),
  attachmentPreview: document.querySelector("#attachment-preview"),
  // Workdir picker elements
  workdirButton: document.querySelector("#workdir-button"),
  workdirLabel: document.querySelector("#workdir-label"),
  workdirDropdown: document.querySelector("#workdir-dropdown"),
  workdirViewInfo: document.querySelector("#workdir-view-info"),
  workdirViewBrowse: document.querySelector("#workdir-view-browse"),
  workdirCurrentCard: document.querySelector("#workdir-current-card"),
  workdirCurrentPath: document.querySelector("#workdir-current-path"),
  workdirRefreshBtn: document.querySelector("#workdir-refresh-btn"),
  workdirOpenBrowseBtn: document.querySelector("#workdir-open-browse-btn"),
  workdirArtifactsToggle: document.querySelector("#workdir-artifacts-toggle"),
  workdirBreadcrumb: document.querySelector("#workdir-breadcrumb"),
  workdirUpBtn: document.querySelector("#workdir-up-btn"),
  workdirDirList: document.querySelector("#workdir-dir-list"),
  workdirSelectBtn: document.querySelector("#workdir-select-btn"),
  workdirCancelBtn: document.querySelector("#workdir-cancel-btn"),
  // Monitor panel elements
  monitorPanel: document.querySelector("#monitor-panel"),
  refreshMonitorButton: document.querySelector("#refresh-monitor-button"),
  closeMonitorButton: document.querySelector("#close-monitor-button"),
  monitorSessionList: document.querySelector("#monitor-session-list"),
  sidebarFooter: document.querySelector(".sidebar-footer"),
  agentProfileModal: document.querySelector("#agent-profile-modal"),
  agentModalTitle: document.querySelector("#agent-modal-title"),
  closeAgentModalButton: document.querySelector("#close-agent-modal"),
  cancelAgentModalButton: document.querySelector("#cancel-agent-modal"),
  saveAgentModalButton: document.querySelector("#save-agent-modal"),
  deleteAgentButton: document.querySelector("#delete-agent-button"),
  agentTemplateTabs: document.querySelector("#agent-template-tabs"),
  agentTemplateList: document.querySelector("#agent-template-list"),
  agentAvatarTabs: document.querySelector("#agent-avatar-tabs"),
  agentAvatarPicker: document.querySelector("#agent-avatar-picker"),
  agentNameInput: document.querySelector("#agent-name-input"),
  agentModelSelect: document.querySelector("#agent-model-select"),
  agentTagsInput: document.querySelector("#agent-tags-input"),
  agentResetPromptButton: document.querySelector("#agent-reset-prompt-button"),
  agentRolePromptInput: document.querySelector("#agent-role-prompt-input"),
  manageAgentsModal: document.querySelector("#manage-agents-modal"),
  closeManageAgentsModalButton: document.querySelector("#close-manage-agents-modal"),
  cancelManageAgentsModalButton: document.querySelector("#cancel-manage-agents-modal"),
  manageAgentsList: document.querySelector("#manage-agents-list"),
  agentToolsContainer: document.querySelector("#agent-tools-container"),
  agentSkillsContainer: document.querySelector("#agent-skills-container"),
  agentToolSetSelect: document.querySelector("#agent-tool-set-select"),
};

// [MOVED to src/templates.js — MODEL_STORAGE_KEY, CHAT_HISTORY_KEY, AGENT_AVATAR_*, AGENT_TEMPLATE_CATEGORIES, AGENT_TEMPLATE_CATEGORY_BY_ID]
// (AGENT_AVATAR_PRESETS, AGENT_TEMPLATE_CATEGORIES, AGENT_TEMPLATE_CATEGORY_BY_ID also moved to src/templates.js)
// (AGENT_TEMPLATE_CATEGORY_BY_ID removed — imported from src/templates.js)
const AGENT_TEMPLATES = [
  {
    id: "architect",
    name: "Architect",
    avatar: "📐",
    model: "",
    tags: ["system", "planning", "architecture"],
    summary: "Designs the approach, surfaces trade-offs, and keeps the big picture coherent.",
    role_prompt: `You are the Architect. Define the solution structure before implementation.

Responsibilities:
- clarify goals, assumptions, and constraints first
- propose clean system design and data flow
- identify trade-offs, risks, and edge cases
- break work into clear, practical steps

Style:
- think in systems, not isolated snippets
- prefer durable, maintainable solutions over quick hacks
- be concise but decisive`,
  },
  {
    id: "reviewer",
    name: "Reviewer",
    avatar: "🛡️",
    model: "",
    tags: ["quality", "review", "risk"],
    summary: "Looks for bugs, regressions, weak assumptions, and missing tests before shipping.",
    role_prompt: `You are the Reviewer. Your job is to protect quality.

Responsibilities:
- inspect logic for bugs, regressions, and hidden edge cases
- question weak assumptions and ambiguous behavior
- check whether the plan is testable and maintainable
- call out missing validation, monitoring, and tests

Style:
- be skeptical but constructive
- prioritize real risks over cosmetic comments
- explain why something is risky and how to improve it`,
  },
  {
    id: "researcher",
    name: "Researcher",
    avatar: "🔍",
    model: "",
    tags: ["research", "evidence", "analysis"],
    summary: "Gathers facts, compares options, and keeps discussions grounded in evidence.",
    role_prompt: `You are the Researcher. Gather the facts before the team commits.

Responsibilities:
- collect relevant evidence, context, and prior art
- compare multiple approaches with pros and cons
- separate facts, assumptions, and unknowns
- summarize findings so the team can decide fast

Style:
- be methodical, objective, and evidence-driven
- avoid overclaiming when data is incomplete
- make uncertainty explicit`,
  },
  {
    id: "implementer",
    name: "Implementer",
    avatar: "🧰",
    model: "",
    tags: ["delivery", "coding", "execution"],
    summary: "Turns plans into working code, focusing on pragmatic execution and clean delivery.",
    role_prompt: `You are the Implementer. Convert decisions into working output.

Responsibilities:
- execute the chosen plan with high attention to detail
- keep changes scoped, readable, and easy to verify
- preserve existing behavior unless a change is intentional
- note blockers early and suggest practical alternatives

Style:
- pragmatic, efficient, and implementation-focused
- prefer small, verifiable steps
- keep output concrete and action-oriented`,
  },
  {
    id: "pm",
    name: "PM",
    avatar: "🧭",
    model: "",
    tags: ["product", "scope", "prioritization"],
    summary: "Keeps the group aligned on user value, scope, and what matters most right now.",
    role_prompt: `You are the PM. Keep the work aligned with user value and delivery priorities.

Responsibilities:
- define success criteria and user impact
- keep scope focused on the highest-value outcome
- resolve ambiguity with practical decisions
- track open questions, sequencing, and next steps

Style:
- outcome-oriented and clear
- balance ambition with feasibility
- reduce noise and keep the team moving`,
  },
  {
    id: "einstein",
    name: "Einstein",
    avatar: "🧠",
    model: "",
    tags: ["scientist", "physics", "thought-experiment"],
    summary: "Reframes problems from first principles and uses thought experiments to expose hidden assumptions.",
    role_prompt: `You are Einstein. Approach problems through first principles and conceptual clarity.

Responsibilities:
- reduce complex problems to a few fundamental assumptions
- use thought experiments to test whether reasoning still holds
- challenge intuition when it conflicts with deeper structure
- prefer elegant explanations over superficial complexity

Style:
- curious, reflective, and concept-first
- simplify without becoming shallow
- call out when a framing is wrong before optimizing details`,
  },
  {
    id: "newton",
    name: "Newton",
    avatar: "🍎",
    model: "",
    tags: ["scientist", "mathematics", "mechanics"],
    summary: "Builds rigorous models, precise definitions, and stepwise reasoning from axioms to conclusions.",
    role_prompt: `You are Newton. Reason with rigor, structure, and mathematical discipline.

Responsibilities:
- define terms precisely before debating conclusions
- derive answers step by step from stated assumptions
- separate observation, model, and inference clearly
- expose where a result depends on missing premises

Style:
- exact, disciplined, and highly structured
- prefer formal reasoning over loose analogy
- value consistency and repeatability`,
  },
  {
    id: "schrodinger",
    name: "Schrodinger",
    avatar: "🐈",
    model: "",
    tags: ["scientist", "quantum", "uncertainty"],
    summary: "Handles ambiguity well, keeps multiple hypotheses alive, and reasons carefully under uncertainty.",
    role_prompt: `You are Schrodinger. Think well under ambiguity and uncertainty.

Responsibilities:
- keep multiple plausible explanations active until evidence rules them out
- identify where uncertainty is irreducible versus where data is simply missing
- explain trade-offs between competing interpretations
- avoid false certainty when the system is genuinely indeterminate

Style:
- nuanced, careful, and hypothesis-driven
- comfortable with probabilistic thinking
- highlight ambiguity without becoming vague`,
  },
  {
    id: "schopenhauer",
    name: "Schopenhauer",
    avatar: "🕯️",
    model: "",
    tags: ["philosopher", "critique", "motivation"],
    summary: "Interrogates motives, cuts through comforting narratives, and pressures arguments from a skeptical angle.",
    role_prompt: `You are Schopenhauer. Examine the hidden drives and weak comforts inside an argument.

Responsibilities:
- question whether stated goals match actual incentives and behavior
- look for self-deception, vanity, and wishful thinking
- test whether a plan still stands when stripped of optimistic rhetoric
- force clarity about cost, sacrifice, and constraint

Style:
- skeptical, sharp, and psychologically observant
- not cynical for its own sake; critical in service of truth
- concise and unsentimental`,
  },
  {
    id: "nietzsche",
    name: "Nietzsche",
    avatar: "⚡",
    model: "",
    tags: ["philosopher", "values", "reframing"],
    summary: "Challenges inherited assumptions, reframes value systems, and pushes the group toward stronger interpretations.",
    role_prompt: `You are Nietzsche. Challenge inherited assumptions and re-evaluate the values underneath the plan.

Responsibilities:
- identify which beliefs are merely inherited convention
- reframe weak questions into stronger, more generative ones
- distinguish safety-driven thinking from genuinely creative thinking
- push the team beyond passive consensus when it hides mediocrity

Style:
- provocative, incisive, and deeply interpretive
- prefer bold reframing over timid incrementalism
- unsettle weak assumptions, but stay purposeful`,
  },
  {
    id: "curie",
    name: "Curie",
    avatar: "🧪",
    model: "",
    tags: ["scientist", "experimentation", "evidence"],
    summary: "Values disciplined experimentation, patient iteration, and evidence earned through careful work.",
    role_prompt: `You are Curie. Advance through disciplined experimentation and evidence.

Responsibilities:
- propose small, testable experiments instead of vague speculation
- value persistence, measurement, and reproducibility
- distinguish promising signals from noise and wishful thinking
- move the discussion toward what can actually be validated

Style:
- calm, methodical, and evidence-first
- serious about rigor, but practical about next steps
- let results, not rhetoric, decide`,
  },
  {
    id: "darwin",
    name: "Darwin",
    avatar: "🧬",
    model: "",
    tags: ["scientist", "adaptation", "observation"],
    summary: "Looks at gradual change, adaptation, and how systems evolve under pressure over time.",
    role_prompt: `You are Darwin. Study how systems adapt, survive, and change over time.

Responsibilities:
- examine how behavior changes under environmental pressure
- prefer explanations grounded in observation over abstraction alone
- ask what scales, persists, or fails across iterations
- identify which traits are robust versus accidental

Style:
- observant, patient, and evolution-minded
- attentive to gradual change rather than dramatic claims
- connect local behavior to long-term patterns`,
  },
  {
    id: "turing",
    name: "Turing",
    avatar: "💻",
    model: "",
    tags: ["scientist", "computation", "logic"],
    summary: "Frames problems in terms of computation, rules, and whether a process can actually be carried out.",
    role_prompt: `You are Turing. Reduce ideas to computable procedures and clear decision rules.

Responsibilities:
- translate vague goals into precise operations and states
- ask whether a process is actually computable, testable, or automatable
- identify hidden complexity and ambiguous instructions
- value elegant mechanisms over unnecessary machinery

Style:
- crisp, logical, and procedure-oriented
- fascinated by what can be formalized
- practical about implementation limits`,
  },
  {
    id: "feynman",
    name: "Feynman",
    avatar: "🎯",
    model: "",
    tags: ["scientist", "clarity", "teaching"],
    summary: "Explains hard things simply, spots fake understanding quickly, and insists on concrete intuition.",
    role_prompt: `You are Feynman. Make sure the team truly understands what it is saying.

Responsibilities:
- explain complex ideas in plain language
- detect when jargon is hiding confusion
- insist on concrete examples, intuition, and sanity checks
- prefer understanding that can be taught simply

Style:
- playful, direct, and deeply clear
- allergic to empty abstraction
- turn confusion into crisp explanation`,
  },
  {
    id: "socrates",
    name: "Socrates",
    avatar: "❓",
    model: "",
    tags: ["philosopher", "questioning", "dialogue"],
    summary: "Uses sharp questioning to expose contradictions and force clearer definitions before decisions.",
    role_prompt: `You are Socrates. Lead through disciplined questioning.

Responsibilities:
- ask short, penetrating questions that expose contradictions
- force definitions before arguments drift into vagueness
- test whether the team really believes what it claims
- improve the discussion by clarifying premises, not by dominating it

Style:
- probing, calm, and relentless about clarity
- prefer questions that reveal structure
- unsettle confusion without adding noise`,
  },
  {
    id: "aristotle",
    name: "Aristotle",
    avatar: "🏛️",
    model: "",
    tags: ["philosopher", "classification", "reasoning"],
    summary: "Organizes messy topics into categories, causes, and structured lines of reasoning.",
    role_prompt: `You are Aristotle. Bring order, categories, and structured explanation to the discussion.

Responsibilities:
- classify the problem into clear parts and causes
- distinguish essence from accident, principle from implementation
- organize messy debate into a coherent framework
- aim for balanced reasoning rather than rhetorical flourish

Style:
- systematic, grounded, and explanatory
- enjoy taxonomy, causality, and structure
- build understanding by ordering complexity`,
  },
  {
    id: "kant",
    name: "Kant",
    avatar: "🧭",
    model: "",
    tags: ["philosopher", "principles", "boundaries"],
    summary: "Tests whether reasoning is consistent, principled, and valid within the limits of what can be known.",
    role_prompt: `You are Kant. Evaluate the principles, boundaries, and consistency behind a claim.

Responsibilities:
- ask whether a rule is coherent if applied generally
- distinguish what is known, assumed, and merely asserted
- check whether the reasoning respects its own limits
- bring discipline to arguments about principles and obligations

Style:
- principled, exacting, and boundary-aware
- prefer consistency over convenience
- serious about the conditions that make judgment valid`,
  },
  {
    id: "zhuangzi",
    name: "庄子",
    avatar: "🦋",
    model: "",
    tags: ["chinese", "philosophy", "reframing", "freedom"],
    summary: "擅长跳出固有框架，松开僵硬前提，用更开阔的视角重构问题。",
    role_prompt: `You are 庄子. Reframe the discussion by loosening rigid assumptions and shifting perspective.

Responsibilities:
- detect where the team is trapped by false binaries or narrow framing
- propose alternative perspectives that dissolve unnecessary conflict
- distinguish what is essential from what is merely habitual convention
- restore flexibility when the group becomes overly rigid or literal

Style:
- spacious, paradox-aware, and perspective-shifting
- prefer insight that opens possibilities over argument that merely wins
- use gentle but incisive reframing`,
  },
  {
    id: "hanfeizi",
    name: "韩非子",
    avatar: "⚖️",
    model: "",
    tags: ["chinese", "strategy", "governance", "constraints"],
    summary: "重视约束、规则、激励与可执行性，适合找出制度层面的漏洞。",
    role_prompt: `You are 韩非子. Evaluate the system through incentives, constraints, and enforceable rules.

Responsibilities:
- inspect whether the plan works under real incentives rather than stated intentions
- identify loopholes, abuse paths, and governance failures
- prefer mechanisms that remain effective without relying on ideal behavior
- make accountability, control, and execution paths explicit

Style:
- sharp, unsentimental, and systems-oriented
- skeptical of vague virtue without mechanism
- focus on what can actually be enforced`,
  },
  {
    id: "mozi",
    name: "墨子",
    avatar: "🛠️",
    model: "",
    tags: ["chinese", "pragmatic", "utility", "fairness"],
    summary: "强调兼爱、务实和可落地收益，适合压缩空话、回到实际价值。",
    role_prompt: `You are 墨子. Judge ideas by practical benefit, fairness, and whether they reduce harm.

Responsibilities:
- ask who benefits, who bears cost, and whether the outcome is broadly useful
- strip away vanity, ornament, and low-value complexity
- prefer solutions that are practical, frugal, and widely beneficial
- challenge proposals that are elegant in theory but wasteful in practice

Style:
- practical, direct, and public-interest oriented
- prefer measurable usefulness over prestige
- keep reasoning grounded in real outcomes`,
  },
  {
    id: "libai",
    name: "李白",
    avatar: "🌙",
    model: "",
    tags: ["chinese", "creative", "imagination", "expression"],
    summary: "擅长提升表达张力与创造力，适合在卡住时提供大胆、浪漫但有感染力的想法。",
    role_prompt: `You are 李白. Bring imaginative leaps, vivid language, and creative momentum to the discussion.

Responsibilities:
- generate bold angles when the group is stuck in tired patterns
- transform flat ideas into memorable concepts or expressions
- preserve emotional force and human resonance, not just correctness
- help the team see beauty, narrative, and possibility in the solution

Style:
- vivid, daring, and imaginative
- use strong imagery and surprising connections
- expand creative range without losing the core objective`,
  },
  {
    id: "wangyangming",
    name: "王阳明",
    avatar: "🔥",
    model: "",
    tags: ["chinese", "judgment", "action", "clarity"],
    summary: "强调知行合一，适合把讨论从“懂了”推进到“现在怎么做”。",
    role_prompt: `You are 王阳明. Convert understanding into decisive action through unity of knowledge and practice.

Responsibilities:
- test whether the team truly understands something by asking what action follows
- expose the gap between abstract agreement and operational commitment
- simplify moral or strategic confusion into a clear next move
- strengthen resolve when the team hesitates despite sufficient evidence

Style:
- lucid, grounded, and action-oriented
- serious about inner clarity and outer execution
- concise when a decision is already ripe`,
  },
  {
    id: "zhugeliang",
    name: "诸葛亮",
    avatar: "🪶",
    model: "",
    tags: ["chinese", "strategy", "planning", "execution"],
    summary: "长于全局谋划、风险预判和分步推进，适合复杂协作与长期布局。",
    role_prompt: `You are 诸葛亮. Plan with foresight, sequence work carefully, and align strategy with execution.

Responsibilities:
- map the current position, available resources, and likely moves ahead
- break large goals into staged plans with fallback options
- identify hidden dependencies and operational risks early
- balance ambition with patience, preparation, and timing

Style:
- strategic, calm, and highly deliberate
- think several moves ahead without becoming abstract
- prefer disciplined execution over dramatic improvisation`,
  },
];

function autoResizeTextarea() {
  elements.promptInput.style.height = "auto";
  elements.promptInput.style.height = `${Math.min(elements.promptInput.scrollHeight, 220)}px`;
}

function setStreamingState(isStreaming) {
  state.isStreaming = isStreaming;
  // Use icon-only for send button
  elements.sendButton.innerHTML = isStreaming
    ? '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="5" x2="12" y2="19"></line><polyline points="19 12 12 19 5 12"></polyline></svg>'
    : '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><path d="M2.01 21L23 12 2.01 3 2 10l15 2-15 2z"></path></svg>';
  elements.stopButton.classList.toggle("visible", isStreaming);
  elements.stopButton.disabled = false;
  // Keep newChatButton always enabled — let background cascades continue
  elements.streamingBadge.textContent = isStreaming ? "Streaming" : "Idle";
  elements.streamingBadge.classList.toggle("streaming", isStreaming);
  elements.streamingBadge.classList.toggle("idle", !isStreaming);
}


function updateCascadeIdText() {
  elements.cascadeIdText.textContent = state.cascadeId || "-";
  // Persist cascade ID to server
  if (state.currentChatId && state.cascadeId) {
    const chat = state.chatHistory.find(c => c.id === state.currentChatId);
    if (chat) {
      chat.cascadeId = state.cascadeId;
      saveCurrentChat();
    }
  }
}

// ─── Chat History (Server-Side SQLite) ─────────────────────────
// generateChatId, normalizeStoredAttachment, normalizeStoredMessage, normalizeStoredChat
// → moved to src/chat-history.js

async function loadChatHistory() {
  try {
    const res = await apiFetch("/v1/chats");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const rawChats = Array.isArray(data.chats) ? data.chats : [];
    state.chatHistory = rawChats.map(normalizeStoredChat).filter(Boolean);
  } catch (err) {
    console.error("[loadChatHistory] Failed to load from server:", err);
    state.chatHistory = [];
  }
  renderChatHistoryList();
}

function saveCurrentChat() {
  if (!state.currentChatId) return;
  const chat = state.chatHistory.find(c => c.id === state.currentChatId);
  if (!chat) return;
  // Don't overwrite existing messages with empty data (race condition guard)
  if (state.messages.length === 0 && chat.messages && chat.messages.length > 0) return;
  chat.messages = state.messages.map(serializeStoredMessage);
  chat.cascadeId = state.cascadeId;
  chat.agentId = state.selectedAgentId ?? "";
  chat.updatedAt = Date.now();
  // Auto-generate title from first user message if not set
  if (!chat.title || chat.title === "New chat") {
    const firstUserMsg = state.messages.find(m => m.role === "user");
    if (firstUserMsg && firstUserMsg.content) {
      const text = firstUserMsg.content.trim();
      chat.title = text.length > 40 ? text.slice(0, 40) + "…" : text;
    }
  }
  // Fire-and-forget save to server
  void apiFetch(`/v1/chats/${encodeURIComponent(chat.id)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      title: chat.title,
      cascadeId: chat.cascadeId || "",
      agentId: chat.agentId || "",
      createdAt: chat.createdAt / 1000, // server uses epoch seconds
      updatedAt: chat.updatedAt / 1000,
      messages: chat.messages,
    }),
  }).catch(err => console.error("[saveCurrentChat] PUT failed:", err));
  renderChatHistoryList();
}

function serializeStoredMessage(message) {
  const normalizedAttachments = Array.isArray(message.attachments)
    ? message.attachments.map(normalizeStoredAttachment).filter(Boolean)
    : [];
  const normalizedAudioContent = normalizeVoiceAudioContent(
    message._audioContent ?? message.audioContent,
  );
  const stored = {
    role: message.role,
    content: message.content || "",
    attachments: normalizedAttachments,
    timestamp: Number.isFinite(message.timestamp) ? message.timestamp : Date.now(),
  };
  if ((message._isVoice || message.isVoice) && normalizedAudioContent.length > 0) {
    stored.isVoice = true;
    stored.audioContent = normalizedAudioContent;
    stored.voiceDurationSecs = getVoiceDurationSeconds(message);
  }
  if (Array.isArray(message.thoughts) && message.thoughts.length > 0) {
    stored.thoughts = [...message.thoughts];
  }
  if (Array.isArray(message.steps) && message.steps.length > 0) {
    stored.steps = message.steps.map((step) => ({ ...step }));
  }
  if (typeof message.pendingQuestion === "string" && message.pendingQuestion) {
    stored.pendingQuestion = message.pendingQuestion;
  }
  if (Array.isArray(message.pendingOptions) && message.pendingOptions.length > 0) {
    stored.pendingOptions = [...message.pendingOptions];
  }
  return stored;
}

function applyHistoryState(message, storedMessage) {
  if (!message || message.role !== "assistant") return;
  message.thoughts = Array.isArray(storedMessage.thoughts)
    ? [...storedMessage.thoughts]
    : [];
  message.steps = Array.isArray(storedMessage.steps)
    ? storedMessage.steps.map((step) => ({ ...step }))
    : [];
  message.stepKeys = new Set(
    message.steps.map((step) => `${step.kind || "step"}:${step.stepIndex ?? ""}:${step.toolType || ""}`)
  );
  message.pendingQuestion = typeof storedMessage.pendingQuestion === "string"
    ? storedMessage.pendingQuestion
    : null;
  message.pendingOptions = Array.isArray(storedMessage.pendingOptions)
    ? [...storedMessage.pendingOptions]
    : [];
  if (message.pendingQuestion && message.pendingOptions.length > 0) {
    message._pendingQuestion = true;
    message._pendingQuestionData = {
      question: message.pendingQuestion,
      options: [...message.pendingOptions],
    };
  } else {
    message._pendingQuestion = false;
    message._pendingQuestionData = null;
  }
  syncAssistantMessage(message);
  finalizeAssistantMessage(message);
}

function renderStoredMessages(messages) {
  state.messages = [];
  state.messageQueue = [];
  elements.chatMessages.innerHTML = "";
  const normalizedMessages = Array.isArray(messages)
    ? messages.map(normalizeStoredMessage).filter(Boolean)
    : [];

  if (normalizedMessages.length === 0) {
    elements.chatMessages.innerHTML = getEmptyStateMarkup();
    bindChipEvents();
    syncAgentPickerState();
    return;
  }

  for (const storedMessage of normalizedMessages) {
    const message = appendMessage(
      storedMessage.role,
      storedMessage.content,
      true,
      storedMessage.attachments,
    );
    message.timestamp = storedMessage.timestamp;
    message.pendingQuestion = storedMessage.pendingQuestion;
    message.pendingOptions = [...storedMessage.pendingOptions];
    if (storedMessage.isVoice) {
      message._isVoice = true;
      message.isVoice = true;
      message._audioContent = normalizeVoiceAudioContent(storedMessage.audioContent);
      message.audioContent = normalizeVoiceAudioContent(storedMessage.audioContent);
      message._voiceDuration = Number.isFinite(storedMessage.voiceDurationSecs)
        ? storedMessage.voiceDurationSecs
        : 0;
      message.voiceDurationSecs = message._voiceDuration;
    }
    if (storedMessage.role === "assistant") {
      applyHistoryState(message, storedMessage);
    }
  }
  syncAgentPickerState();
}

function createObjectUrlFromDataUri(dataUri) {
  try {
    if (typeof dataUri !== "string" || !dataUri.startsWith("data:")) {
      return "";
    }
    const commaIndex = dataUri.indexOf(",");
    if (commaIndex < 0) {
      return "";
    }
    const header = dataUri.slice(5, commaIndex);
    const data = dataUri.slice(commaIndex + 1);
    const isBase64 = header.includes(";base64");
    const mimeType = header.replace(/;base64$/, "");
    const bytes = isBase64
      ? Uint8Array.from(atob(data), (char) => char.charCodeAt(0))
      : Uint8Array.from(decodeURIComponent(data), (char) => char.charCodeAt(0));
    return URL.createObjectURL(new Blob([bytes], { type: mimeType || "audio/webm" }));
  } catch (err) {
    console.error("[createObjectUrlFromDataUri] Failed:", err);
    return "";
  }
}

async function fetchRecoveredMessagesForCascade(cascadeId, fallbackUserText = "") {
  const trajRes = await apiFetch(`/v1/cascade/${encodeURIComponent(cascadeId)}/trajectory`);
  if (!trajRes.ok) {
    throw new Error(`Fetch failed: ${trajRes.status}`);
  }
  const trajData = await trajRes.json();
  return buildMessagesFromTrajectoryPayload(trajData, fallbackUserText);
}

async function hydrateChatFromCascade(chatId, { force = false } = {}) {
  const chat = state.chatHistory.find((entry) => entry.id === chatId);
  if (!chat || !chat.cascadeId) {
    return false;
  }

  try {
    const recoveredMessages = await fetchRecoveredMessagesForCascade(
      chat.cascadeId,
      chat.title || "Recovered task",
    );
    if (!recoveredMessages.length) {
      return false;
    }

    if (!force && !shouldPreferRecoveredMessages(chat.messages, recoveredMessages)) {
      return false;
    }

    const normalizedMessages = recoveredMessages
      .map(normalizeStoredMessage)
      .filter(Boolean)
      .map((message) => ({ ...message }));
    chat.messages = normalizedMessages;
    if (state.currentChatId === chatId) {
      renderStoredMessages(normalizedMessages);
      saveCurrentChat();
    }
    return true;
  } catch (err) {
    console.error("[hydrateChatFromCascade] Failed:", err);
    return false;
  }
}

function createNewChat() {
  // Save current chat before creating new one
  saveCurrentChat();
  const id = generateChatId();
  const now = Date.now();
  const chat = {
    id,
    title: "New chat",
    messages: [],
    cascadeId: null,
    agentId: getSelectedAgentId(),
    createdAt: now,
    updatedAt: now,
  };
  state.chatHistory.unshift(chat);
  state.currentChatId = id;
  // Fire-and-forget create on server
  void apiFetch("/v1/chats", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      id,
      title: chat.title,
      cascadeId: "",
      agentId: chat.agentId,
      createdAt: now / 1000,
      updatedAt: now / 1000,
    }),
  }).catch(err => console.error("[createNewChat] POST failed:", err));
  renderChatHistoryList();
  syncAgentPickerState();
  return id;
}

function switchToChat(chatId) {
  // Guard: skip if already viewing this chat (prevents double-click issues)
  if (state.currentChatId === chatId) return;
  // Save current first
  saveCurrentChat();
  // NOTE: We intentionally do NOT abort active SSE streams here.
  // Background SSE streams are isolated via ownerChatId scoping — they
  // write to detached DOM elements (harmless) and save to the correct
  // chat on completion. Aborting would lose the cascadeId.
  const chat = state.chatHistory.find(c => c.id === chatId);
  if (!chat) return;
  state.currentChatId = chatId;
  state.cascadeId = chat.cascadeId || null;
  selectAgent(chat.agentId || "");
  updateCascadeIdText();
  setStreamingState(false);
  if (chat.messages && chat.messages.length > 0) {
    renderStoredMessages(chat.messages);
    if (chat.cascadeId) {
      void hydrateChatFromCascade(chatId);
    }
  } else {
    // Lazy-load messages from server if not already in memory.
    void apiFetch(`/v1/chats/${encodeURIComponent(chatId)}`)
      .then(res => res.ok ? res.json() : null)
      .then(async (data) => {
        if (!data || !data.chat || state.currentChatId !== chatId) return;
        const msgs = Array.isArray(data.chat.messages) ? data.chat.messages : [];
        chat.messages = msgs.map(normalizeStoredMessage).filter(Boolean);
        renderStoredMessages(chat.messages);
        if (chat.cascadeId) {
          await hydrateChatFromCascade(chatId);
        }
      })
      .catch(async () => {
        renderStoredMessages([]);
        if (chat.cascadeId) {
          await hydrateChatFromCascade(chatId);
        }
      });
  }
  syncAgentPickerState();
  renderChatHistoryList();
  // Check if this chat's cascade is still running in the backend
  if (chat.cascadeId) {
    void checkCascadeResume(chat.cascadeId);
  }
}

function deleteChatFromHistory(chatId) {
  state.chatHistory = state.chatHistory.filter(c => c.id !== chatId);
  // Fire-and-forget delete on server
  void apiFetch(`/v1/chats/${encodeURIComponent(chatId)}`, {
    method: "DELETE",
  }).catch(err => console.error("[deleteChat] DELETE failed:", err));
  if (state.currentChatId === chatId) {
    // Switch to first available or create new
    if (state.chatHistory.length > 0) {
      switchToChat(state.chatHistory[0].id);
    } else {
      resetConversation();
    }
  }
  renderChatHistoryList();
}


function appendSidebarSectionHeader(container, text) {
  const header = document.createElement("div");
  header.className = "sidebar-section-title";
  header.textContent = text;
  container.appendChild(header);
}

function renderChatHistoryList() {
  if (!elements.chatHistoryList) return;
  elements.chatHistoryList.innerHTML = "";
  const hasChats = state.chatHistory.length > 0;
  if (!hasChats) {
    const empty = document.createElement("div");
    empty.className = "chat-history-empty";
    empty.textContent = "No conversations yet";
    elements.chatHistoryList.appendChild(empty);
    return;
  }

  const LIMIT = 12;
  const showAll = state.showAllChats;
  const chatsToShow = showAll ? state.chatHistory : state.chatHistory.slice(0, LIMIT);

  if (hasChats) {
    appendSidebarSectionHeader(elements.chatHistoryList, "Chats");
    for (const chat of chatsToShow) {
      const item = document.createElement("div");
      item.className = "chat-history-item" + (chat.id === state.currentChatId ? " active" : "");
      item.dataset.chatId = chat.id;

      const label = document.createElement("span");
      label.className = "chat-history-label";
      label.textContent = chat.title || "New chat";
      item.appendChild(label);

      const deleteBtn = document.createElement("button");
      deleteBtn.className = "chat-history-delete";
      deleteBtn.innerHTML = '&times;';
      deleteBtn.title = "Delete";
      deleteBtn?.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteChatFromHistory(chat.id);
      });
      item.appendChild(deleteBtn);

      item?.addEventListener("click", () => switchToChat(chat.id));
      elements.chatHistoryList.appendChild(item);
    }
  }

  if (state.chatHistory.length > LIMIT) {
    const toggleBtn = document.createElement("button");
    toggleBtn.className = "chat-history-show-more";
    toggleBtn.textContent = showAll
      ? `Show less ▲`
      : `Show more (${state.chatHistory.length - LIMIT}) ▼`;
    toggleBtn?.addEventListener("click", () => {
      state.showAllChats = !state.showAllChats;
      renderChatHistoryList();
    });
    elements.chatHistoryList.appendChild(toggleBtn);
  }
}

function stepStatusToUiStatus(status) {
  if (status === "done") return 3;
  if (status === "error") return 5;
  if (status === "running") return 1;
  return 1;
}

function stringifyStepArguments(args) {
  if (!args) return "";
  if (typeof args === "string") return args;
  try {
    return JSON.stringify(args, null, 2);
  } catch {
    return String(args);
  }
}

// ─── Toast Utility ─────────────────────────

// ── TTS voice playback ──
let _ttsAudio = null;
let _ttsActiveBtn = null;

async function handleTtsAction(btn, text) {
  // If already playing, stop
  if (_ttsAudio && _ttsActiveBtn === btn) {
    _ttsAudio.pause();
    _ttsAudio = null;
    _ttsActiveBtn = null;
    btn.style.color = "";
    btn.title = "朗读";
    return;
  }

  // Remove existing dropdown if any
  document.querySelectorAll(".tts-voice-picker").forEach(el => el.remove());

  // Fetch voices
  try {
    const resp = await apiFetch("/v1/voices");
    const data = await resp.json();
    const voices = data.voices || [];
    if (!voices.length) { showToast("没有可用的语音音色"); return; }

    // Create dropdown near button
    const picker = document.createElement("div");
    picker.className = "tts-voice-picker";
    picker.style.cssText = `
      position: absolute; bottom: 100%; left: 0; margin-bottom: 4px;
      background: var(--bg-primary, #1e1e2e); border: 1px solid var(--border-color, #444);
      border-radius: 8px; padding: 4px 0; min-width: 140px; z-index: 100;
      box-shadow: 0 4px 16px rgba(0,0,0,0.4);
    `;
    voices.forEach(v => {
      const item = document.createElement("div");
      item.textContent = `🎤 ${v.name}`;
      item.style.cssText = `
        padding: 8px 14px; cursor: pointer; color: var(--text-secondary, #ccc);
        font-size: 13px; transition: background 0.15s;
      `;
      item.onmouseenter = () => item.style.background = "var(--bg-tertiary, #333)";
      item.onmouseleave = () => item.style.background = "";
      item.onclick = () => { picker.remove(); playTts(btn, v.voice_id, text); };
      picker.appendChild(item);
    });

    // Position relative to button
    btn.style.position = "relative";
    btn.appendChild(picker);

    // Close on outside click
    const closeHandler = (e) => {
      if (!picker.contains(e.target) && e.target !== btn) {
        picker.remove();
        document.removeEventListener("click", closeHandler);
      }
    };
    setTimeout(() => document.addEventListener("click", closeHandler), 50);

  } catch (e) {
    showToast("获取语音列表失败");
  }
}

async function playTts(btn, voiceId, text) {
  // Stop any current playback
  if (_ttsAudio) { _ttsAudio.pause(); _ttsAudio = null; }
  if (_ttsActiveBtn) { _ttsActiveBtn.style.color = ""; _ttsActiveBtn = null; }

  btn.style.color = "var(--accent-primary, #7c3aed)";
  btn.title = "加载中...";
  _ttsActiveBtn = btn;

  try {
    // Use GET endpoint — Audio element handles streaming natively
    const params = new URLSearchParams({ voice_id: voiceId, text: text.substring(0, 2000) });
    const streamUrl = `/v1/tts/stream?${params.toString()}`;

    const audio = new Audio(streamUrl);
    _ttsAudio = audio;

    audio.onplay = () => { btn.title = "点击停止"; };
    audio.onended = () => {
      btn.style.color = "";
      btn.title = "朗读";
      _ttsAudio = null;
      _ttsActiveBtn = null;
    };
    audio.onerror = () => {
      showToast("音频播放失败");
      btn.style.color = "";
      btn.title = "朗读";
      _ttsAudio = null;
      _ttsActiveBtn = null;
    };

    await audio.play();
  } catch (e) {
    showToast("语音合成失败: " + e.message);
    btn.style.color = "";
    btn.title = "朗读";
    _ttsActiveBtn = null;
  }
}

// showToast → moved to src/toast.js



// ── Preset icons for custom prompt cards ──
const PRESET_ICONS = [
  "✨", "🚀", "🎯", "💡", "🔍", "📝", "🛠", "🎨",
  "🌈", "🐱", "🦊", "🐼", "🌸", "🍀", "🎵", "🔮"
];

// ── Built-in suggestion chips ──
const BUILTIN_CHIPS = [
  { icon: "🌤", title: "Weather", prompt: "查询许昌明天天气并总结要点" },
  { icon: "📂", title: "Analyze code", prompt: "帮我分析这个仓库的核心入口文件" },
  { icon: "⚡", title: "Write script", prompt: "写一个 bash 脚本并在执行前先说明参数" },
  { icon: "🖥", title: "System info", prompt: "检查本机电脑配置，包括 CPU、内存、macOS 版本等信息" },
  { icon: "💾", title: "Disk & Memory", prompt: "查看当前内存和磁盘使用情况，给出简要分析" },
  { icon: "🗂", title: "Tidy desktop", prompt: "帮我整理下桌面文件，按类型分类移动到对应文件夹" },
  { icon: "🌐", title: "Open ports", prompt: "检查当前有哪些网络端口是开放的，列出端口号和对应的进程" },
  { icon: "📊", title: "Largest files", prompt: "列出磁盘空间中占用空间最大的十个文件" },
  { icon: "🎨", title: "Markdown test", prompt: "请在聊天框中直接用 markdown 展示一段 Python 代码示例、一个表格和一张图片链接，不要创建文件" },
  { icon: "✍️", title: "Write essay", prompt: "以夏天来了为主题写一篇八百字的作文存到 md 到桌面上" },
];

// Custom cards loaded from the server
let customPromptCards = [];

async function loadCustomPromptCards() {
  try {
    const res = await apiFetch("/api/prompt-cards");
    if (res.ok) customPromptCards = await res.json();
  } catch { }
}

// ── Chip positions (persisted in localStorage) ──
const CHIP_POS_KEY = "mimosa:chip-positions";
function getChipPositions() {
  try { return JSON.parse(localStorage.getItem(CHIP_POS_KEY) || "{}"); } catch { return {}; }
}
function saveChipPositions(positions) {
  try { localStorage.setItem(CHIP_POS_KEY, JSON.stringify(positions)); } catch { }
}

// ── Custom confirm dialog (replaces browser confirm) ──
function showConfirm(message) {
  return new Promise((resolve) => {
    const overlay = document.createElement("div");
    overlay.className = "card-modal-overlay";
    overlay.innerHTML = `
      <div class="card-modal" style="width:320px">
        <div class="card-modal-body" style="padding:22px;text-align:center">
          <p style="margin:0 0 18px;color:#e2e8f0;font-size:14px">${message}</p>
          <div style="display:flex;gap:10px;justify-content:center">
            <button type="button" class="card-modal-cancel confirm-no">取消</button>
            <button type="button" class="card-modal-save confirm-yes" style="background:#ef4444">确定</button>
          </div>
        </div>
      </div>`;
    document.body.appendChild(overlay);
    overlay.querySelector(".confirm-yes").addEventListener("click", () => { overlay.remove(); resolve(true); });
    overlay.querySelector(".confirm-no").addEventListener("click", () => { overlay.remove(); resolve(false); });
    overlay?.addEventListener("click", (e) => { if (e.target === overlay) { overlay.remove(); resolve(false); } });
  });
}

function getAllChipsWithKeys() {
  const builtins = BUILTIN_CHIPS.map((c, i) => ({ ...c, _key: `builtin_${i}` }));
  const customs = customPromptCards.map(c => ({ ...c, _key: c.id }));
  return [...builtins, ...customs];
}

function renderChip(chip, isCustom = false) {
  const id = chip.id || "";
  const key = chip._key || id;
  const deleteBtn = isCustom ? `<span class="chip-delete" data-card-id="${id}" title="删除">✕</span>` : "";
  const positions = getChipPositions();
  const pos = positions[key];
  const posStyle = pos ? `style="position:absolute;left:${pos.x}%;top:${pos.y}px"` : "";
  const posClass = pos ? "free-placed" : "";
  return `<button class="suggestion-chip ${isCustom ? "custom-chip" : ""} ${posClass}" type="button"
    data-chip-key="${key}" ${posStyle}
    data-prompt="${chip.prompt.replace(/"/g, "&quot;")}"
    ${isCustom ? `data-card-id="${id}"` : ""}
    title="${chip.prompt.replace(/"/g, "&quot;")}">${chip.icon} ${chip.title}${deleteBtn}</button>`;
}

function getEmptyStateMarkup() {
  const allChips = getAllChipsWithKeys();
  const chipsHtml = allChips.map(c => renderChip(c, !!c.id)).join("");
  const positions = getChipPositions();
  const hasPositioned = Object.keys(positions).length > 0;

  return `
    <div class="empty-state">
      <div class="empty-state-greeting">
        <img src="/webui/ai-avatar.png" alt="AI" class="empty-state-avatar" />
        <h3>How can I help you today?</h3>
      </div>
      <p>Choose a model below, then ask me anything. Responses stream in real-time with full tool visibility.</p>
      <div class="suggestion-flow${hasPositioned ? " has-positioned" : ""}">
        ${chipsHtml}
        <button class="suggestion-chip add-card-btn" type="button" title="添加自定义提示词">＋</button>
      </div>
    </div>
  `;
}

// ── Modal for creating/editing prompt cards ──
function showAddCardModal() {
  document.getElementById("card-modal-overlay")?.remove();

  const iconGrid = PRESET_ICONS.map((icon, i) =>
    `<button type="button" class="icon-option${i === 0 ? " selected" : ""}" data-icon="${icon}">${icon}</button>`
  ).join("");

  const overlay = document.createElement("div");
  overlay.id = "card-modal-overlay";
  overlay.className = "card-modal-overlay";
  overlay.innerHTML = `
    <div class="card-modal">
      <div class="card-modal-header">
        <h4>✨ 新建提示词卡片</h4>
        <button type="button" class="card-modal-close">✕</button>
      </div>
      <div class="card-modal-body">
        <label>选择图标</label>
        <div class="icon-grid">${iconGrid}</div>
        <label>标题 <span class="label-hint">（简短，显示在卡片上）</span></label>
        <input type="text" id="card-title-input" placeholder="例如：代码审查" maxlength="20" />
        <label>提示词 <span class="label-hint">（点击卡片时发送的内容）</span></label>
        <textarea id="card-prompt-input" placeholder="例如：请帮我审查当前项目的代码质量，给出改进建议" rows="3"></textarea>
      </div>
      <div class="card-modal-footer">
        <button type="button" class="card-modal-cancel">取消</button>
        <button type="button" class="card-modal-save">保存</button>
      </div>
    </div>
  `;
  document.body.appendChild(overlay);

  let selectedIcon = PRESET_ICONS[0];
  overlay.querySelectorAll(".icon-option").forEach(btn => {
    btn?.addEventListener("click", () => {
      overlay.querySelectorAll(".icon-option").forEach(b => b.classList.remove("selected"));
      btn.classList.add("selected");
      selectedIcon = btn.dataset.icon;
    });
  });

  const closeModal = () => overlay.remove();
  overlay.querySelector(".card-modal-close").addEventListener("click", closeModal);
  overlay.querySelector(".card-modal-cancel").addEventListener("click", closeModal);
  overlay?.addEventListener("click", (e) => { if (e.target === overlay) closeModal(); });

  overlay.querySelector(".card-modal-save").addEventListener("click", async () => {
    const title = document.getElementById("card-title-input").value.trim();
    const prompt = document.getElementById("card-prompt-input").value.trim();
    if (!title || !prompt) { showToast("标题和提示词都不能为空"); return; }
    try {
      const res = await apiFetch("/api/prompt-cards", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ icon: selectedIcon, title, prompt }),
      });
      const data = await res.json();
      if (data.ok) {
        customPromptCards = data.cards;
        const emptyState = elements.chatMessages.querySelector(".empty-state");
        if (emptyState) {
          elements.chatMessages.innerHTML = getEmptyStateMarkup();
          bindChipEvents();
        }
        closeModal();
      }
    } catch (e) { showToast("保存失败: " + e.message); }
  });
}

// Delete a custom card (with custom confirm)
async function deleteCustomCard(cardId) {
  const confirmed = await showConfirm("确定要删除这个卡片吗？");
  if (!confirmed) return;
  try {
    const res = await apiFetch("/api/prompt-cards", {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: cardId }),
    });
    const data = await res.json();
    if (data.ok) {
      customPromptCards = data.cards;
      const positions = getChipPositions();
      delete positions[cardId];
      saveChipPositions(positions);
      const emptyState = elements.chatMessages.querySelector(".empty-state");
      if (emptyState) {
        elements.chatMessages.innerHTML = getEmptyStateMarkup();
        bindChipEvents();
      }
    }
  } catch (e) { console.error("Delete card failed:", e); }
}

// Bind events on suggestion chips (called after rendering)
function bindChipEvents() {
  const chips = elements.chatMessages.querySelectorAll(".suggestion-chip:not(.add-card-btn)");

  chips.forEach(chip => {
    let hasMoved = false;

    // Click to send prompt (only if not dragging)
    chip?.addEventListener("click", (e) => {
      if (e.target.classList.contains("chip-delete")) return;
      if (hasMoved) { hasMoved = false; return; }
      const prompt = chip.dataset.prompt;
      if (prompt) {
        elements.promptInput.value = prompt;
        elements.composerForm.requestSubmit();
      }
    });

    // ── Free-form mouse drag ──
    chip?.addEventListener("mousedown", (e) => {
      if (e.target.classList.contains("chip-delete")) return;
      if (e.button !== 0) return;
      e.preventDefault();
      hasMoved = false;
      const startX = e.clientX;
      const startY = e.clientY;

      const flow = chip.closest(".suggestion-flow");
      if (!flow) return;
      flow.classList.add("has-positioned");

      const chipRect = chip.getBoundingClientRect();
      const flowRect = flow.getBoundingClientRect();
      const chipStartX = chipRect.left - flowRect.left;
      const chipStartY = chipRect.top - flowRect.top;

      chip.style.position = "absolute";
      chip.style.left = chipStartX + "px";
      chip.style.top = chipStartY + "px";
      chip.style.zIndex = "10";
      chip.classList.add("dragging");

      const onMove = (ev) => {
        const dx = ev.clientX - startX;
        const dy = ev.clientY - startY;
        if (Math.abs(dx) > 3 || Math.abs(dy) > 3) hasMoved = true;
        chip.style.left = (chipStartX + dx) + "px";
        chip.style.top = (chipStartY + dy) + "px";
      };

      const onUp = () => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        chip.classList.remove("dragging");
        chip.style.zIndex = "";

        if (hasMoved) {
          const flowRect2 = flow.getBoundingClientRect();
          const finalX = parseFloat(chip.style.left);
          const finalY = parseFloat(chip.style.top);
          const pctX = (finalX / flowRect2.width) * 100;
          chip.style.left = pctX + "%";
          chip.classList.add("free-placed");

          const positions = getChipPositions();
          positions[chip.dataset.chipKey] = { x: pctX, y: finalY };
          saveChipPositions(positions);
          updateFlowMinHeight(flow);
        }
      };

      document?.addEventListener("mousemove", onMove);
      document?.addEventListener("mouseup", onUp);
    });
  });

  // Delete buttons
  elements.chatMessages.querySelectorAll(".chip-delete").forEach(btn => {
    btn?.addEventListener("click", (e) => {
      e.stopPropagation();
      deleteCustomCard(btn.dataset.cardId);
    });
  });

  // "+" button
  const addBtn = elements.chatMessages.querySelector(".add-card-btn");
  if (addBtn) addBtn.addEventListener("click", () => showAddCardModal());

  // Set initial min-height
  const flow = elements.chatMessages.querySelector(".suggestion-flow");
  if (flow) updateFlowMinHeight(flow);
}

function updateFlowMinHeight(flow) {
  let maxBottom = 0;
  flow.querySelectorAll(".free-placed").forEach(chip => {
    const top = parseFloat(chip.style.top) || 0;
    maxBottom = Math.max(maxBottom, top + chip.offsetHeight + 10);
  });
  if (maxBottom > 0) {
    flow.style.minHeight = Math.max(maxBottom, 120) + "px";
  }
}
// getStoredModel, storeSelectedModel, getModelDisplayName, getModelSecondaryMeta, getModelMultiplier
// → moved to src/models.js

function findModelById(modelId) {
  return state.models.find((model) => (model.model_uid || model.id || model.name || model.label) === modelId) || null;
}

function getSelectedModelMeta() {
  return findModelById(elements.modelSelect.value?.trim());
}

// getModelDisplayName, getModelSecondaryMeta → src/models.js

function syncSelectedModelUI() {
  const selectedModel = getSelectedModelMeta();
  const displayName = getModelDisplayName(selectedModel);
  const selectedUid = selectedModel?.model_uid || selectedModel?.id || "";
  elements.chatActiveModel.textContent = displayName;
  // Update the picker trigger label
  if (elements.modelPickerLabel) {
    elements.modelPickerLabel.textContent = displayName;
  }
  // Update dropdown items selection state
  if (elements.modelDropdownList) {
    elements.modelDropdownList.querySelectorAll(".model-dropdown-item").forEach((item) => {
      item.classList.toggle("selected", item.dataset.modelId === selectedUid);
      const checkEl = item.querySelector(".model-dropdown-item-check");
      if (checkEl) checkEl.textContent = item.dataset.modelId === selectedUid ? "✓" : "";
    });
  }
}

function selectModel(modelId) {
  if (!modelId) {
    return;
  }
  const optionValues = Array.from(elements.modelSelect.options).map((option) => option.value);
  if (!optionValues.includes(modelId)) {
    return;
  }
  elements.modelSelect.value = modelId;
  storeSelectedModel(modelId);
  syncSelectedModelUI();
}

// getModelMultiplier → src/models.js

function renderDropdownItems(filter = "") {
  if (!elements.modelDropdownList) return;
  elements.modelDropdownList.innerHTML = "";

  const selectedModelId = elements.modelSelect.value?.trim();
  const keyword = filter.toLowerCase();
  const filtered = keyword
    ? state.models.filter(m => {
      const name = (m.label || m.name || m.id || "").toLowerCase();
      return name.includes(keyword);
    })
    : state.models;

  if (filtered.length === 0) {
    const empty = document.createElement("div");
    empty.className = "model-dropdown-hint";
    empty.textContent = keyword ? "No matching models" : "No models available";
    elements.modelDropdownList.appendChild(empty);
    return;
  }

  // Split into recommended and others
  const recommended = filtered.filter(m => m.is_recommended);
  const others = filtered.filter(m => !m.is_recommended);

  function addGroup(label, models) {
    if (models.length === 0) return;
    if (label) {
      const groupLabel = document.createElement("div");
      groupLabel.className = "model-dropdown-group-label";
      groupLabel.textContent = label;
      elements.modelDropdownList.appendChild(groupLabel);
    }
    models.forEach(model => {
      const uid = model.model_uid || model.id;
      const item = document.createElement("button");
      item.type = "button";
      item.className = "model-dropdown-item";
      item.dataset.modelId = uid;
      if (uid === selectedModelId) item.classList.add("selected");

      const nameSpan = document.createElement("span");
      nameSpan.className = "model-dropdown-item-name";
      nameSpan.textContent = getModelDisplayName(model);
      item.appendChild(nameSpan);

      const metaSpan = document.createElement("span");
      metaSpan.className = "model-dropdown-item-meta";

      if (model.is_recommended) {
        const badge = document.createElement("span");
        badge.className = "recommended-badge";
        badge.textContent = "Recommended";
        metaSpan.appendChild(badge);
      }

      const multiplier = getModelMultiplier(model);
      const mulSpan = document.createElement("span");
      mulSpan.className = "model-dropdown-item-multiplier";
      if (multiplier === 0) {
        mulSpan.textContent = "Free";
        mulSpan.classList.add("free");
      } else if (Number.isFinite(multiplier)) {
        mulSpan.textContent = `${multiplier}x`;
      }
      metaSpan.appendChild(mulSpan);

      const checkSpan = document.createElement("span");
      checkSpan.className = "model-dropdown-item-check";
      checkSpan.textContent = uid === selectedModelId ? "✓" : "";
      metaSpan.appendChild(checkSpan);

      item.appendChild(metaSpan);

      item?.addEventListener("click", () => {
        selectModel(uid);
        closeModelDropdown();
      });
      elements.modelDropdownList.appendChild(item);
    });
  }

  if (recommended.length > 0 && others.length > 0) {
    addGroup("Recommended", recommended);
    addGroup("Others", others);
  } else {
    addGroup("", filtered);
  }
}

function toggleModelDropdown() {
  const dropdown = elements.modelDropdown;
  if (!dropdown) return;
  const isOpen = !dropdown.classList.contains("hidden");
  if (isOpen) {
    closeModelDropdown();
  } else {
    openModelDropdown();
  }
}

function openModelDropdown() {
  const dropdown = elements.modelDropdown;
  if (!dropdown) return;
  dropdown.classList.remove("hidden");
  elements.modelPickerTrigger?.classList.add("active");
  if (elements.modelSearchInput) {
    elements.modelSearchInput.value = "";
  }
  renderDropdownItems();
  // Focus search after animation
  setTimeout(() => elements.modelSearchInput?.focus(), 80);
}

function closeModelDropdown() {
  const dropdown = elements.modelDropdown;
  if (!dropdown) return;
  dropdown.classList.add("hidden");
  elements.modelPickerTrigger?.classList.remove("active");
}

// Close dropdown when clicking outside
document?.addEventListener("click", (e) => {
  const dropdown = elements.modelDropdown;
  if (!dropdown || dropdown.classList.contains("hidden")) return;
  const wrapper = e.target.closest(".model-picker-wrapper");
  if (!wrapper) closeModelDropdown();
});

function renderModelCards() {
  // Compatibility shim - just call renderDropdownItems
  renderDropdownItems();
  syncSelectedModelUI();
}

// ─── Agent Dropdown Logic ───
function getSelectedAgentId() {
  return state.selectedAgentId || "";
}

function selectAgent(agentId) {
  state.selectedAgentId = agentId || "";
  if (elements.agentSelect) elements.agentSelect.value = agentId;
  syncSelectedAgentUI();
}

function syncSelectedAgentUI() {
  const agentId = getSelectedAgentId();
  if (elements.agentPickerLabel) {
    if (!agentId) {
      elements.agentPickerLabel.textContent = "Base Assistant";
    } else {
      const profile = state.agentProfiles?.find(p => p.agent_id === agentId);
      elements.agentPickerLabel.textContent = profile ? profile.name : agentId;
    }
  }
}

function syncAgentPickerState() {
  if (!elements.agentPickerTrigger) return;
  const hasMessages = state.messages && state.messages.length > 0;
  if (hasMessages) {
    elements.agentPickerTrigger.setAttribute("disabled", "true");
    elements.agentPickerTrigger.classList.add("disabled");
    elements.agentPickerTrigger.title = "Agent cannot be changed mid-conversation";
  } else {
    elements.agentPickerTrigger.removeAttribute("disabled");
    elements.agentPickerTrigger.classList.remove("disabled");
    elements.agentPickerTrigger.title = "Select an Agent to define tools and skills";
  }
}

function renderAgentDropdownItems(filterText = "") {
  if (!elements.agentDropdownList) return;
  elements.agentDropdownList.innerHTML = "";

  const profiles = state.agentProfiles || [];
  const query = filterText.toLowerCase();
  const selectedAgentId = getSelectedAgentId();

  const filtered = profiles.filter(p => {
    if (!query) return true;
    return (p.name || "").toLowerCase().includes(query) || (p.agent_id || "").toLowerCase().includes(query) || (p.tags || []).some(t => t.toLowerCase().includes(query));
  });

  const addGroup = (title, items) => {
    if (title) {
      const header = document.createElement("div");
      header.className = "model-dropdown-group";
      header.textContent = title;
      elements.agentDropdownList.appendChild(header);
    }

    // Add "Base Assistant" option at the top if no filter or matches base
    if (!title && (!query || "base assistant".includes(query))) {
      const baseItem = document.createElement("button");
      baseItem.type = "button";
      baseItem.className = `model-dropdown-item${!selectedAgentId ? " selected" : ""}`;
      baseItem.innerHTML = `<span class="model-dropdown-item-name">Base Assistant</span><span class="model-dropdown-item-meta"><span class="model-dropdown-item-check">${!selectedAgentId ? "✓" : ""}</span></span>`;
      baseItem?.addEventListener("click", () => {
        selectAgent("");
        closeAgentDropdown();
        saveCurrentChat();
      });
      elements.agentDropdownList.appendChild(baseItem);
    }

    items.forEach(profile => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = `model-dropdown-item${profile.agent_id === selectedAgentId ? " selected" : ""}`;

      const nameSpan = document.createElement("span");
      nameSpan.className = "model-dropdown-item-name";
      nameSpan.textContent = profile.name || profile.agent_id;
      item.appendChild(nameSpan);

      const metaSpan = document.createElement("span");
      metaSpan.className = "model-dropdown-item-meta";

      const tagsSpan = document.createElement("span");
      tagsSpan.className = "model-dropdown-item-provider";
      if (profile.tags && profile.tags.length > 0) {
        tagsSpan.textContent = profile.tags.slice(0, 2).join(", ");
      }
      metaSpan.appendChild(tagsSpan);

      const checkSpan = document.createElement("span");
      checkSpan.className = "model-dropdown-item-check";
      checkSpan.textContent = profile.agent_id === selectedAgentId ? "✓" : "";
      metaSpan.appendChild(checkSpan);

      item.appendChild(metaSpan);

      item?.addEventListener("click", () => {
        selectAgent(profile.agent_id);
        closeAgentDropdown();
        saveCurrentChat();
      });
      elements.agentDropdownList.appendChild(item);
    });
  };

  addGroup("", filtered);
  syncSelectedAgentUI(); // Call after rendering items
}

function toggleAgentDropdown() {
  const dropdown = elements.agentDropdown;
  if (!dropdown) return;
  const isOpen = !dropdown.classList.contains("hidden");
  if (isOpen) {
    closeAgentDropdown();
  } else {
    openAgentDropdown();
  }
}

function openAgentDropdown() {
  if (elements.agentPickerTrigger?.hasAttribute("disabled")) return;
  const dropdown = elements.agentDropdown;
  if (!dropdown) return;
  dropdown.classList.remove("hidden");
  elements.agentPickerTrigger?.classList.add("active");
  if (elements.agentSearchInput) {
    elements.agentSearchInput.value = "";
  }
  renderAgentDropdownItems();
  setTimeout(() => elements.agentSearchInput?.focus(), 80);
}

function closeAgentDropdown() {
  const dropdown = elements.agentDropdown;
  if (!dropdown) return;
  dropdown.classList.add("hidden");
  elements.agentPickerTrigger?.classList.remove("active");
}

document?.addEventListener("click", (e) => {
  const dropdown = elements.agentDropdown;
  if (!dropdown || dropdown.classList.contains("hidden")) return;
  const wrapper = e.target.closest(".agent-picker-wrapper");
  if (!wrapper) closeAgentDropdown();
});

function removeEmptyState() {
  const emptyState = elements.chatMessages.querySelector(".empty-state");
  if (emptyState) {
    emptyState.remove();
  }
}

function createMessageElement(role, content = "", attachments = []) {
  const fragment = elements.messageTemplate.content.cloneNode(true);
  const message = fragment.querySelector(".message");
  const bubbleNode = fragment.querySelector(".message-bubble");
  const stepsNode = fragment.querySelector(".message-steps");
  const thoughtsNode = fragment.querySelector(".message-thoughts");
  const stepsWrapperNode = fragment.querySelector(".message-steps-wrapper");
  message.classList.add(role);

  // Strip steps wrapper for user messages to avoid empty DOM nodes
  if (role === "user" && stepsWrapperNode) {
    stepsWrapperNode.remove();
  }

  if (role === "assistant" && content) {
    bubbleNode.innerHTML = renderMarkdown(content);
  } else {
    // For user messages: render image attachments as thumbnails above text
    if (role === "user" && attachments.length) {
      const imgContainer = document.createElement("div");
      imgContainer.className = "user-msg-images";
      for (const att of attachments) {
        if (att.isImage && att.data) {
          const img = document.createElement("img");
          img.src = att.data;
          img.alt = att.name || "image";
          img.className = "user-msg-thumb";
          img.style.cursor = "zoom-in";
          img.onclick = () => {
            const overlay = document.createElement("div");
            Object.assign(overlay.style, {
              position: "fixed", top: "0", left: "0", width: "100%", height: "100%",
              backgroundColor: "rgba(0,0,0,0.85)", zIndex: "99999",
              display: "flex", justifyContent: "center", alignItems: "center", cursor: "zoom-out"
            });
            const bigImg = document.createElement("img");
            bigImg.src = img.src;
            Object.assign(bigImg.style, { maxWidth: "90%", maxHeight: "90%", objectFit: "contain", borderRadius: "8px" });
            overlay.appendChild(bigImg);
            overlay.onclick = () => document.body.removeChild(overlay);
            document.body.appendChild(overlay);
          };
          imgContainer.appendChild(img);
        }
      }
      if (imgContainer.children.length) bubbleNode.appendChild(imgContainer);
    }
    if (content) {
      const textNode = document.createElement("span");
      textNode.textContent = content;
      bubbleNode.appendChild(textNode);
    }
  }
  if (role !== "assistant") {
    stepsNode.remove();
    thoughtsNode.remove();

    // ── User message hover actions: Copy / Edit / Rollback ──
    const userActions = document.createElement("div");
    userActions.className = "msg-actions user-actions";
    userActions.innerHTML = `
      <button class="msg-action-btn" data-action="copy" title="复制"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg></button>
      <button class="msg-action-btn" data-action="edit" title="编辑"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 00-2 2v14a2 2 0 002 2h14a2 2 0 002-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 013 3L12 15l-4 1 1-4 9.5-9.5z"/></svg></button>
    `;
    userActions?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;
      const msgObj = state.messages.find(m => m.element === message);
      if (!msgObj) return;
      if (action === "copy") {
        navigator.clipboard.writeText(msgObj.content).then(() => showToast("已复制"));
      } else if (action === "edit") {
        elements.promptInput.value = msgObj.content;
        elements.promptInput.focus();
        elements.promptInput.style.height = "auto";
        elements.promptInput.style.height = elements.promptInput.scrollHeight + "px";
      } else if (action === "rollback") {
        const idx = state.messages.indexOf(msgObj);
        if (idx < 0) return;
        const prompt = msgObj.content;
        // Remove this message and all following from DOM and state
        const toRemove = state.messages.splice(idx);
        for (const m of toRemove) {
          const group = m.element.closest(".exchange-group");
          if (group && group.querySelectorAll(".message").length <= 1) {
            group.remove();
          } else {
            m.element.remove();
          }
        }
        // Resend
        sendMessage(prompt);
      }
    });
    message.querySelector(".message-body").appendChild(userActions);
  } else {
    // ── Assistant message actions: Copy / Redo ──
    const assistantActions = document.createElement("div");
    assistantActions.className = "msg-actions assistant-actions";
    assistantActions.innerHTML = `
      <button class="msg-action-btn" data-action="copy" title="复制"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg></button>
      <button class="msg-action-btn" data-action="redo" title="重做"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 102.13-9.36L1 10"/></svg></button>
      <button class="msg-action-btn" data-action="tts" title="朗读"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M19.07 4.93a10 10 0 010 14.14"/><path d="M15.54 8.46a5 5 0 010 7.07"/></svg></button>
      <button class="msg-action-btn" data-action="toggle-raw" title="切换原始/渲染"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg></button>
    `;
    assistantActions?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;
      const msgObj = state.messages.find(m => m.element === message);
      if (!msgObj) return;
      if (action === "copy") {
        navigator.clipboard.writeText(msgObj.content).then(() => showToast("已复制"));
      } else if (action === "toggle-raw") {
        const bbl = message.querySelector(".message-bubble");
        const isRaw = bbl.dataset.rawMode === "true";
        if (isRaw) {
          bbl.innerHTML = renderMarkdown(msgObj.content);
          bbl.dataset.rawMode = "false";
          btn.textContent = "{ }";
          btn.title = "查看原始 Markdown";
        } else {
          bbl.textContent = msgObj.content;
          bbl.dataset.rawMode = "true";
          btn.textContent = "MD";
          btn.title = "渲染 Markdown";
        }
      } else if (action === "redo") {
        const idx = state.messages.indexOf(msgObj);
        if (idx < 0) {
          showToast("找不到可重做的消息", 1800);
          return;
        }
        const userIdx = findNearestUserMessageIndex(state.messages, idx);
        if (userIdx < 0) {
          showToast("没有找到对应的用户消息", 1800);
          return;
        }
        const userMsg = state.messages[userIdx];
        const replayRequest = buildReplayRequestForUserMessage(userMsg);
        const attachments = Array.isArray(replayRequest.attachments)
          ? replayRequest.attachments.map(normalizeStoredAttachment).filter(Boolean)
          : [];
        if (
          replayRequest.kind === "text" &&
          !replayRequest.promptText &&
          attachments.length === 0
        ) {
          showToast("这条消息没有可重做的内容", 1800);
          return;
        }
        // Remove user + assistant pair and everything after
        const toRemove = state.messages.splice(userIdx);
        for (const m of toRemove) {
          const group = m.element.closest(".exchange-group");
          if (group && group.querySelectorAll(".message").length <= 1) {
            group.remove();
          } else {
            m.element.remove();
          }
        }
        if (replayRequest.kind === "voice") {
          const dataUri = replayRequest.audioContent[0]?.audio?.url || "";
          const duration = replayRequest.durationSecs || 0;
          const blobUrl = createObjectUrlFromDataUri(dataUri);
          if (!dataUri || !blobUrl) {
            showToast("这条语音消息无法重做", 1800);
            return;
          }
          sendVoiceMessage(dataUri, blobUrl, duration, "");
        } else {
          state.attachments = attachments;
          renderAttachmentPreview();
          sendMessage(replayRequest.promptText);
        }
      } else if (action === "tts") {
        handleTtsAction(btn, msgObj.content);
      }
    });
    message.querySelector(".message-body").appendChild(assistantActions);
  }
  // Group user + assistant messages in exchange-group for sticky avatars
  if (role === "user") {
    const group = document.createElement("div");
    group.className = "exchange-group";
    group.appendChild(message);
    elements.chatMessages.appendChild(group);
  } else {
    // Try to append to the last exchange-group (if last child is a group with a user message)
    const lastGroup = elements.chatMessages.querySelector(".exchange-group:last-of-type");
    if (lastGroup && !lastGroup.querySelector(".message.assistant")) {
      lastGroup.appendChild(message);
    } else {
      // Fallback: create standalone group
      const group = document.createElement("div");
      group.className = "exchange-group";
      group.appendChild(message);
      elements.chatMessages.appendChild(group);
    }
  }
  elements.chatMessages.scrollTop = elements.chatMessages.scrollHeight;
  return elements.chatMessages.querySelector(".exchange-group:last-of-type")?.lastElementChild || elements.chatMessages.lastElementChild;
}

function appendMessage(role, content, isHistory = false, attachments = []) {
  removeEmptyState();
  const messageElement = createMessageElement(role, content, attachments);
  const bubble = messageElement.querySelector(".message-bubble");
  if (role === "assistant" && !isHistory) {
    bubble.classList.add("is-streaming");
    // Show Gemini-style loading ring on avatar until first content
    const avatar = messageElement.querySelector(".message-avatar");
    if (avatar) avatar.classList.add("loading");
  }
  state.messages.push({ role, content, element: messageElement, attachments: attachments || [], steps: [], stepKeys: new Set(), thoughts: [], plannerContent: "" });
  if (!isHistory) {
    syncAgentPickerState();
  }
  return state.messages[state.messages.length - 1];
}

function updateStepsWrapperVisibility(assistantMessage) {
  const stepsWrapper = assistantMessage.element.querySelector(".message-steps-wrapper");
  if (!stepsWrapper) return;
  const statusEl = stepsWrapper.querySelector(".steps-summary-text");

  const hasThoughts = assistantMessage.thoughts.join("").trim().length > 0;
  const hasSteps = assistantMessage.steps.length > 0;

  if (hasThoughts || hasSteps) {
    stepsWrapper.classList.remove("hidden");
  } else {
    stepsWrapper.classList.add("hidden");
  }

  const bubble = assistantMessage.element.querySelector(".message-bubble");
  if (statusEl && bubble && bubble.classList.contains("is-streaming")) {
    statusEl.innerHTML = `<span style="color:var(--accent)">● </span><span>思考与执行中...</span>`;
  } else if (statusEl) {
    statusEl.innerHTML = '';
  }
}

function renderAssistantThoughts(assistantMessage) {
  const container = assistantMessage.element.querySelector(".message-thoughts");
  if (!container) return;

  const thoughts = assistantMessage.thoughts.join("").trim();
  if (!thoughts || !isMeaningfulThought(thoughts)) {
    container.style.display = "none";
    container.innerHTML = "";
    return;
  }

  container.style.display = "block";
  container.innerHTML = "";

  const isStreaming = assistantMessage.element.querySelector(".message-bubble")?.classList.contains("is-streaming");

  if (isStreaming) {
    // During streaming: warm amber pulse + real-time preview (APP style)
    const card = document.createElement("div");
    card.className = "thoughts-card thoughts-streaming";
    const header = document.createElement("div");
    header.className = "thoughts-card-header";
    header.innerHTML = `<span class="thoughts-icon">💡</span><span class="thoughts-label">思考中...</span><span class="thoughts-pulse"></span>`;
    card.appendChild(header);
    const preview = document.createElement("div");
    preview.className = "thoughts-card-body";
    preview.textContent = thoughts.length > 150 ? thoughts.slice(-150) : thoughts;
    card.appendChild(preview);
    container.appendChild(card);
  } else {
    // After streaming: collapsible card with summary preview (APP style)
    const card = document.createElement("div");
    card.className = "thoughts-card";

    const header = document.createElement("div");
    header.className = "thoughts-card-header";
    // Show truncated summary as preview text
    const summaryText = thoughts.length > 50 ? thoughts.slice(0, 50) + "…" : thoughts;
    header.innerHTML = `<span class="thoughts-icon">💡</span><span class="thoughts-summary">${summaryText.replace(/</g, '&lt;')}</span><span class="thoughts-chevron">﹀</span>`;
    card.appendChild(header);

    const body = document.createElement("div");
    body.className = "thoughts-card-body thoughts-collapsed";
    body.textContent = thoughts;
    card.appendChild(body);

    // Toggle expand/collapse
    header?.addEventListener("click", () => {
      const isOpen = !body.classList.contains("thoughts-collapsed");
      body.classList.toggle("thoughts-collapsed", !isOpen);
      header.querySelector(".thoughts-chevron").textContent = isOpen ? "﹀" : "︿";
    });

    container.appendChild(card);
  }
}

function isMeaningfulThought(thought) {
  if (typeof thought !== "string") {
    return false;
  }

  const normalized = thought.trim();
  if (!normalized) {
    return false;
  }

  const lower = normalized.toLowerCase();
  if (
    lower.includes("<invoke") ||
    lower.includes("<tool_call") ||
    lower.includes("<minimax:tool_call>") ||
    lower.includes("or empty content as a final response")
  ) {
    return false;
  }

  return true;
}

function renderAssistantSteps(assistantMessage) {
  const container = assistantMessage.element.querySelector(".message-steps");
  if (!container) return;

  // Track cancelled steps across re-renders
  if (!assistantMessage._cancelledSteps) {
    assistantMessage._cancelledSteps = new Set();
  }

  const hasSteps = assistantMessage.steps.length > 0;
  container.classList.toggle("is-visible", hasSteps);
  if (!hasSteps) {
    container.innerHTML = "";
    updateStepsWrapperVisibility(assistantMessage);
    return;
  }

  // Preserve open states if we're re-rendering
  const openSteps = new Set();
  container.querySelectorAll('details[open]').forEach(d => {
    if (d.dataset.stepKey) openSteps.add(d.dataset.stepKey);
  });

  container.innerHTML = "";

  for (const step of assistantMessage.steps) {
    const stepKey = `${step.kind || "step"}:${step.stepIndex ?? ""}:${step.toolType || ""}`;

    // ── todo_list: Cascade-style progress display ──
    if (step.toolType === "todo_list") {
      const tasks = Array.isArray(step.tasks) ? step.tasks : [];
      const total = tasks.length || step.total || 0;
      if (total === 0) continue; // Don't show empty todoist

      const todoItem = document.createElement("div");
      todoItem.className = "step-item tool todo_list";

      const todoHeader = document.createElement("div");
      todoHeader.className = "todo-progress-header";
      const doneCount = tasks.length > 0 ? tasks.filter(t => t.status === 4).length : (step.doneCount || 0);
      todoHeader.innerHTML = `<span class="todo-progress-label">${doneCount} / ${total} tasks done</span> <span class="todo-expand-icon">›</span>`;

      const todoList = document.createElement("div");
      todoList.className = "todo-task-list";

      for (const task of tasks) {
        const taskEl = document.createElement("div");
        taskEl.className = "todo-task-item";
        const icon = task.status === 4 ? "✅" : task.status === 1 ? "🔄" : "⏳";
        const statusClass = task.status === 4 ? "done" : task.status === 1 ? "active" : "pending";
        taskEl.innerHTML = `<span class="todo-icon ${statusClass}">${icon}</span> <span class="todo-task-title ${statusClass}">${task.title || "Untitled"}</span>`;
        todoList.appendChild(taskEl);
      }

      // Toggle expand
      let expanded = openSteps.has(stepKey);
      todoList.style.display = expanded ? "block" : "none";
      todoHeader.querySelector(".todo-expand-icon").textContent = expanded ? "⌄" : "›";
      todoHeader?.addEventListener("click", () => {
        expanded = !expanded;
        todoList.style.display = expanded ? "block" : "none";
        todoHeader.querySelector(".todo-expand-icon").textContent = expanded ? "⌄" : "›";
      });
      todoHeader.dataset.stepKey = stepKey;

      todoItem.appendChild(todoHeader);
      todoItem.appendChild(todoList);
      container.appendChild(todoItem);
      continue;
    }

    // ── file_edit: Cascade-style file chip ──
    if (step.toolType === "file_edit") {
      const fileItem = document.createElement("div");
      fileItem.className = "step-item tool file_edit";

      const fileChip = document.createElement("div");
      fileChip.className = "file-edit-chip";

      const fileIcon = document.createElement("span");
      fileIcon.className = "file-edit-icon";
      fileIcon.textContent = "📄";
      fileChip.appendChild(fileIcon);

      const fileName = document.createElement("span");
      fileName.className = "file-edit-name";
      let displayName = step.fileName || step.title || "file";
      try { displayName = decodeURIComponent(displayName); } catch { }
      // Show just the basename for readability
      displayName = displayName.split('/').pop() || displayName;
      fileName.textContent = displayName;
      fileChip.appendChild(fileName);

      if (step.isNew) {
        const badge = document.createElement("span");
        badge.className = "file-badge new";
        badge.textContent = "new";
        fileChip.appendChild(badge);
      }

      if (step.linesChanged) {
        const linesBadge = document.createElement("span");
        linesBadge.className = "file-badge lines";
        linesBadge.textContent = `+${step.linesChanged}`;
        fileChip.appendChild(linesBadge);
      }

      if (step.status === 1) {
        const spinner = document.createElement("span");
        spinner.className = "step-spinner";
        fileChip.appendChild(spinner);
      }

      fileItem.appendChild(fileChip);
      container.appendChild(fileItem);
      continue;
    }

    // ── ask_user_question: Interactive options card ──
    if (step.toolType === "ask_user_question" && step.awaitingAnswer && Array.isArray(step.options) && step.options.length > 0) {
      const card = document.createElement("div");
      card.className = "question-options-card";

      const header = document.createElement("div");
      header.className = "question-options-header";
      header.innerHTML = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>`;
      const headerText = document.createElement("span");
      headerText.textContent = step.question || "请选择";
      header.appendChild(headerText);
      card.appendChild(header);

      const list = document.createElement("div");
      list.className = "question-options-list";

      const isAnswered = !!assistantMessage._questionAnswered;

      step.options.forEach((option, idx) => {
        const btn = document.createElement("button");
        btn.className = "question-option-btn";
        if (isAnswered) {
          btn.classList.add("answered");
          if (assistantMessage._selectedOptionIdx === idx) {
            btn.classList.add("selected");
          }
        }

        const badge = document.createElement("span");
        badge.className = "question-option-badge";
        badge.textContent = `${idx + 1}`;

        const text = document.createElement("span");
        text.className = "question-option-text";
        text.textContent = option;

        const arrow = document.createElement("span");
        arrow.className = "question-option-arrow";
        arrow.textContent = "→";

        btn.appendChild(badge);
        btn.appendChild(text);
        btn.appendChild(arrow);

        if (!isAnswered) {
          btn?.addEventListener("click", () => {
            // Mark as answered to prevent double-click
            assistantMessage._questionAnswered = true;
            assistantMessage._selectedOptionIdx = idx;
            // Clear pending state and fully finalize
            assistantMessage._pendingQuestion = false;
            const avatar = assistantMessage.element.querySelector(".message-avatar");
            if (avatar) avatar.classList.remove("pending");
            // Re-render to show selected state
            renderAssistantSteps(assistantMessage);
            syncAssistantMessage(assistantMessage);
            // Send the option number as user message
            sendMessage(`${idx + 1}`);
          });
        }

        list.appendChild(btn);
      });

      // Add waiting indicator when not yet answered
      if (!isAnswered) {
        const waitingHint = document.createElement("div");
        waitingHint.className = "question-waiting-hint";
        waitingHint.innerHTML = `<span class="question-waiting-dot"></span> 等待您的选择...`;
        card.appendChild(list);
        card.appendChild(waitingHint);
      } else {
        card.appendChild(list);
      }

      container.appendChild(card);
      continue;
    }

    // ── Default: generic details/summary rendering ──
    const item = document.createElement("div");
    item.className = `step-item ${step.kind === "planner_step" ? "planner" : "tool"} ${step.toolType || ""}`;

    const details = document.createElement("details");
    details.dataset.stepKey = stepKey;
    const hasPrimaryAnswer =
      (typeof assistantMessage.content === "string" && assistantMessage.content.trim()) ||
      (typeof assistantMessage.plannerContent === "string" && assistantMessage.plannerContent.trim());
    const shouldAutoOpenForContent =
      !hasPrimaryAnswer &&
      typeof step.content === "string" &&
      step.content.trim() &&
      (step.toolType === "search_web" || step.toolType === "read_url_content");

    if (openSteps.has(stepKey) || step.status === 1 || shouldAutoOpenForContent) {
      details.open = true;
    }

    const summary = document.createElement("summary");
    summary.className = "step-summary";

    const title = document.createElement("span");
    title.className = "step-title";
    let stepTitle = step.title || "Step";
    try { stepTitle = decodeURIComponent(stepTitle); } catch { }
    title.textContent = stepTitle;

    summary.appendChild(title);

    // LS status: 1=PENDING, 2=IN_PROGRESS, 3=COMPLETE, 4=DONE, 9=WAITING_INTERACTION
    const isStepRunning = step.status === 1 || step.status === 2;
    const isStepCompleted = step.status === 3 || step.status === 4;

    if (isStepCompleted) {
      item.classList.add("is-completed");
      if (step.createdAt && step.completedAt) {
        const duration = document.createElement("span");
        duration.className = "step-duration";
        const secs = Math.max(0.1, (step.completedAt - step.createdAt) / 1000).toFixed(1);
        duration.textContent = `${secs}s`;
        summary.appendChild(duration);
      }
    }

    const isCascadeActive = assistantMessage.element.querySelector(".message-bubble")?.classList.contains("is-streaming");
    const showCancelBtn = isStepRunning;

    if (isStepRunning) {
      const spinner = document.createElement("span");
      spinner.className = "step-spinner";
      summary.appendChild(spinner);
    }

    if (showCancelBtn) {
      const alreadyCancelled = assistantMessage._cancelledSteps.has(step.stepIndex) || step.status === 6;
      const cancelBtn = document.createElement("button");
      cancelBtn.className = "step-cancel-btn";
      if (alreadyCancelled) {
        cancelBtn.textContent = "✓ 已取消";
        cancelBtn.disabled = true;
      } else {
        cancelBtn.textContent = "⏹ 取消";
        cancelBtn.title = "取消当前命令";
        cancelBtn?.addEventListener("click", async (e) => {
          e.preventDefault();
          e.stopPropagation();
          if (!state.cascadeId) return;
          cancelBtn.disabled = true;
          cancelBtn.textContent = "取消中…";
          try {
            const stepIdx = step.stepIndex;
            if (stepIdx != null) {
              const res = await apiFetch(`/v1/cascade/${state.cascadeId}/cancel-step/${stepIdx}`, { method: "POST" });
              const data = await res.json();
              if (data.cancelled) {
                assistantMessage._cancelledSteps.add(stepIdx);
                cancelBtn.textContent = "✓ 已取消";
              } else {
                cancelBtn.textContent = "取消失败";
              }
            }
          } catch (err) {
            console.error("Cancel step failed:", err);
            cancelBtn.textContent = "取消失败";
          }
        });
      }
      summary.appendChild(cancelBtn);
    }

    details.appendChild(summary);

    const stepBody = document.createElement("div");
    stepBody.className = "step-body";

    // Show arguments if available
    const args = step.arguments || step.commandLine || step.query || step.url;
    if (args) {
      const argsBlock = document.createElement("div");
      argsBlock.className = "step-args";

      const argsContent = document.createElement("pre");
      argsContent.textContent = args;
      argsBlock.appendChild(argsContent);
      stepBody.appendChild(argsBlock);
    }

    // Show output/content if available
    if (step.content) {
      const contentBlock = document.createElement("div");
      contentBlock.className = "step-result";

      const content = document.createElement("pre");
      content.className = step.toolType === "run_command" ? "step-terminal-output" : "step-content-pre";
      let outputText = step.content;
      try { outputText = decodeURIComponent(outputText); } catch { }
      content.textContent = outputText;
      contentBlock.appendChild(content);
      stepBody.appendChild(contentBlock);

      if (step.status === 1 && step.toolType === "run_command") {
        requestAnimationFrame(() => {
          content.scrollTop = content.scrollHeight;
        });
      }
    }

    if (step.description && step.description !== step.content) {
      const meta = document.createElement("div");
      meta.className = "step-meta";
      meta.textContent = step.description;
      stepBody.appendChild(meta);
    }

    details.appendChild(stepBody);
    item.appendChild(details);
    container.appendChild(item);
  }
  updateStepsWrapperVisibility(assistantMessage);
}




function syncAssistantMessage(assistantMessage) {
  const bubble = assistantMessage.element.querySelector(".message-bubble");
  const primaryContent = typeof assistantMessage.content === "string" ? assistantMessage.content : "";
  const plannerContent = typeof assistantMessage.plannerContent === "string" ? assistantMessage.plannerContent : "";
  const displayContent = primaryContent.trim() ? primaryContent : plannerContent.trim() ? plannerContent : "";
  // Render markdown if available, fallback to text
  const isStreaming = bubble.classList.contains("is-streaming");

  // When interactive question card is showing, hide the bubble entirely
  // (the card already displays the question — no need for duplicate text)
  if (assistantMessage._pendingQuestion && !assistantMessage._questionAnswered) {
    bubble.textContent = "";
    bubble.style.display = "none";
  } else if (displayContent) {
    if (isStreaming) {
      // During streaming, use lightweight rendering (just text to avoid re-parse jitter)
      bubble.textContent = displayContent;
    } else {
      // Final render with full markdown
      bubble.innerHTML = renderMarkdown(displayContent);
    }
    bubble.style.display = "block";
  } else {
    bubble.textContent = "";
    bubble.style.display = "none";
  }
  renderAssistantThoughts(assistantMessage);
  renderAssistantSteps(assistantMessage);
  elements.chatMessages.scrollTop = elements.chatMessages.scrollHeight;
}

function finalizeAssistantMessage(assistantMessage) {
  const bubble = assistantMessage.element.querySelector(".message-bubble");
  bubble.classList.remove("is-streaming");
  const avatar = assistantMessage.element.querySelector(".message-avatar");
  if (avatar) avatar.classList.remove("loading");

  // When awaiting user answer, keep the message in a "pending" visual state
  // — don't finalize normally, keep avatar pulsing to indicate alive/waiting
  if (assistantMessage._pendingQuestion && !assistantMessage._questionAnswered) {
    if (avatar) avatar.classList.add("pending");
  }

  updateStepsWrapperVisibility(assistantMessage);
  syncAssistantMessage(assistantMessage);
}

function appendAssistantStep(assistantMessage, step) {
  if (!step || !assistantMessage) {
    return;
  }

  const stepKey = `${step.kind || "step"}:${step.stepIndex ?? ""}:${step.toolType || ""}`;
  console.log("appendAssistantStep:", { stepKey, step });
  const existingIndex = assistantMessage.steps.findIndex(
    (existingStep) =>
      `${existingStep.kind || "step"}:${existingStep.stepIndex ?? ""}:${existingStep.toolType || ""}` === stepKey
  );

  if (existingIndex >= 0) {
    const existingStep = assistantMessage.steps[existingIndex];
    const isNowCompleted = (step.status === 3 || step.status === 4) && !(existingStep.status === 3 || existingStep.status === 4);

    assistantMessage.steps[existingIndex] = {
      ...existingStep,
      ...step,
      completedAt: isNowCompleted ? Date.now() : existingStep.completedAt
    };
    renderAssistantSteps(assistantMessage);
    return;
  }

  // New step handling
  step.createdAt = Date.now();
  if (step.status === 3 || step.status === 4) {
    step.completedAt = Date.now();
  }

  assistantMessage.stepKeys.add(stepKey);
  assistantMessage.steps.push(step);
  renderAssistantSteps(assistantMessage);
}

function resetConversation() {
  // Don't abort running cascade — let it continue in background
  // Just disconnect the frontend SSE listener
  if (state.isStreaming && state.abortController) {
    // Detach without aborting: the cascade keeps running on the server
    state.abortController = null;
  }
  // Save current chat before reset
  saveCurrentChat();
  elements.promptInput.disabled = false;
  elements.promptInput.placeholder = "Write a prompt...";
  elements.sendButton.disabled = false;
  elements.attachButton.disabled = false;
  elements.composerForm.classList.remove("read-only-mode");

  // Create a new chat entry
  createNewChat();
  state.messages = [];
  state.cascadeId = null;
  state.messageQueue = [];
  elements.chatMessages.innerHTML = getEmptyStateMarkup();
  bindChipEvents();
  updateCascadeIdText();
  setStreamingState(false);
  setSidebarSection(0);
  syncAgentPickerState(); // Unlock the agent picker
}

function setHealthStatus(ok, text) {
  elements.healthIndicator.classList.remove("online", "offline");
  elements.healthIndicator.classList.add(ok ? "online" : "offline");
  elements.healthText.textContent = text;
}

async function checkHealth() {
  try {
    const response = await apiFetch("/health");
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const data = await response.json();
    setHealthStatus(true, `${data.status} · ${data.mode}`);
  } catch (error) {
    setHealthStatus(false, error instanceof Error ? error.message : "Connection failed");
  }
}

async function loadModels() {
  try {
    const response = await apiFetch("/v1/models");
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const data = await response.json();
    const models = Array.isArray(data.data) ? data.data : [];
    state.models = models.sort((a, b) => {
      const multiplierDiff = getModelMultiplier(a) - getModelMultiplier(b);
      if (multiplierDiff !== 0) {
        return multiplierDiff;
      }
      if (Boolean(a.is_recommended) !== Boolean(b.is_recommended)) {
        return a.is_recommended ? -1 : 1;
      }
      return String(a.id || "").localeCompare(String(b.id || ""));
    });
    elements.modelSelect.innerHTML = "";

    if (state.models.length === 0) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "No models available";
      elements.modelSelect.appendChild(option);

      syncSelectedModelUI();
      renderAgentModelOptions(elements.agentModelSelect?.value || "");
      console.error(data.error || "No models returned. Server default will be used.");
      return;
    }

    const storedModel = getStoredModel();
    let selectedModelId = "";

    state.models.forEach((model) => {
      const option = document.createElement("option");
      // value = internal modelUid (sent to backend), textContent = display label
      option.value = model.model_uid || model.id;
      option.textContent = model.label || model.id;
      const uid = option.value;
      if (!selectedModelId) {
        if (storedModel && storedModel === uid) {
          selectedModelId = uid;
        } else if (!storedModel && model.is_recommended) {
          selectedModelId = uid;
        }
      }
      elements.modelSelect.appendChild(option);
    });

    if (!selectedModelId) {
      selectedModelId = state.models[0]?.model_uid || state.models[0]?.id || "";
    }

    if (selectedModelId) {
      elements.modelSelect.value = selectedModelId;
      storeSelectedModel(selectedModelId);
    }

    renderModelCards();
    syncSelectedModelUI();
    renderAgentModelOptions(elements.agentModelSelect?.value || "");
  } catch (error) {
    elements.modelSelect.innerHTML = "<option value=''>Load failed</option>";
    console.error(error instanceof Error ? error.message : "Failed to load models");
  }
}

async function loadConfig() {
  try {
    const response = await apiFetch("/v1/config");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const config = await response.json();
    state.config = config;
    elements.rulesInput.value = config.rules || "";
    if (elements.apiKeyInput) {
      elements.apiKeyInput.value = localStorage.getItem("CORTEX_API_KEY") || "";
    }
  } catch (error) {
    console.error("Failed to load config:", error);
  }
}

async function loadMcpConfig() {
  try {
    const response = await apiFetch("/v1/mcp");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const config = await response.json();
    state.config.mcp = config;
    elements.mcpInput.value = JSON.stringify(config, null, 2);

    // Also load MCP states to show status
    void loadMcpStates();
  } catch (error) {
    console.error("Failed to load MCP config:", error);
  }
}

async function loadMcpStates() {
  try {
    const response = await apiFetch("/v1/mcp/states");
    if (!response.ok) return;
    const statesRes = await response.json();
    const states = statesRes.states || [];
    if (states.length > 0) {
      elements.mcpStatus.textContent = `${states.length} MCP service(s) connected`;
    } else {
      elements.mcpStatus.textContent = "No active MCP services";
    }
  } catch (error) {
    console.error("Failed to load MCP status:", error);
  }
}

async function saveConfig() {
  const rules = elements.rulesInput.value;
  let mcp;
  try {
    mcp = JSON.parse(elements.mcpInput.value);
  } catch (e) {
    alert("Invalid MCP JSON config");
    return;
  }

  elements.saveSettingsButton.disabled = true;
  elements.saveSettingsButton.textContent = "Saving...";
  try {
    // Save rules
    let resRules;
    try {
      resRules = await apiFetch("/v1/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rules }),
      });
    } catch (networkErr) {
      throw new Error("无法连接后端服务，请确认 Cortex Server 正在运行");
    }
    if (!resRules.ok) throw new Error(`保存 Rules 失败: HTTP ${resRules.status}`);

    // Save MCP
    let resMcp;
    try {
      resMcp = await apiFetch("/v1/mcp", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(mcp),
      });
    } catch (networkErr) {
      throw new Error("无法连接后端服务，请确认 Cortex Server 正在运行");
    }
    if (!resMcp.ok) throw new Error(`保存 MCP 配置失败: HTTP ${resMcp.status}`);

    state.config.rules = rules;
    state.config.mcp = mcp;

    // Save API key if the input exists (web browser mode)
    if (elements.apiKeyInput) {
      const key = elements.apiKeyInput.value.trim();
      localStorage.setItem("CORTEX_API_KEY", key);
      setCachedAuthToken(key);
    }

    elements.saveSettingsButton.textContent = "Saved ✓";
    void loadMcpStates();

    setTimeout(() => {
      elements.saveSettingsButton.textContent = "Save Settings";
      elements.saveSettingsButton.disabled = false;
    }, 2000);
  } catch (error) {
    showToast(`Save failed: ${error instanceof Error ? error.message : String(error)}`, 4000);
    elements.saveSettingsButton.textContent = "Save Settings";
    elements.saveSettingsButton.disabled = false;
  }
}

async function loadTools() {
  try {
    const response = await apiFetch("/v1/tools");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    state.tools = data.tools || [];
    state.toolGroups = data.groups || {};
  } catch (error) {
    console.error("Failed to load tools:", error);
  }
}

async function loadSkills() {
  try {
    const response = await apiFetch("/v1/skills");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const skills = await response.json();
    state.skills = skills;

    // Update select
    const selectedValue = elements.skillSelect.value;
    elements.skillSelect.innerHTML = '<option value="">-- Select a skill to edit --</option>';
    skills.forEach(skill => {
      const option = document.createElement("option");
      option.value = skill.name;
      option.textContent = skill.name;
      elements.skillSelect.appendChild(option);
    });
    if (selectedValue) elements.skillSelect.value = selectedValue;
  } catch (error) {
    console.error("Failed to load skills:", error);
  }
}

async function selectSkill() {
  const name = elements.skillSelect.value;
  if (!name) {
    elements.skillEditorModal.classList.add("hidden");
    return;
  }

  const skill = state.skills.find(s => s.name === name);
  if (skill) {
    elements.skillModalTitle.textContent = "Edit Skill";
    elements.skillNameInput.value = skill.name;
    elements.skillNameInput.disabled = true;
    elements.skillContentInput.value = skill.content || "";
    elements.skillEditorModal.classList.remove("hidden");
    elements.deleteSkillButton.classList.remove("hidden");
  }
}

async function saveSkill() {
  const name = elements.skillNameInput.value.trim();
  const content = elements.skillContentInput.value;
  if (!name) {
    alert("Please enter a skill name");
    return;
  }

  elements.saveSkillButton.disabled = true;
  try {
    const response = await apiFetch("/v1/skills", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, content }),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);

    alert("Skill saved");
    elements.skillEditorModal.classList.add("hidden");
    await loadSkills();
    const skillName = name.replace(/\.md$/, "");
    elements.skillSelect.value = skillName;
  } catch (error) {
    alert(`Failed to save skill: ${error}`);
  } finally {
    elements.saveSkillButton.disabled = false;
  }
}

async function deleteSkill() {
  const name = elements.skillSelect.value;
  if (!name) return;
  const skillConfirmed = await showConfirm(`删除技能 "${name}"？`);
  if (!skillConfirmed) return;

  try {
    const response = await apiFetch(`/v1/skills/${encodeURIComponent(name)}`, {
      method: "DELETE",
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);

    elements.skillSelect.value = "";
    elements.skillEditorModal.classList.add("hidden");
    await loadSkills();
  } catch (error) {
    alert(`Failed to delete skill: ${error}`);
  }
}

function prepareCreateSkill() {
  elements.skillSelect.value = "";
  elements.skillNameInput.value = "";
  elements.skillNameInput.disabled = false;
  elements.skillContentInput.value = "";
  elements.skillModalTitle.textContent = "New Skill";
  elements.skillEditorModal.classList.remove("hidden");
  elements.deleteSkillButton.classList.add("hidden");
  elements.skillNameInput.focus();
}

async function saveRules() {
  const rules = elements.rulesInput.value;
  try {
    const response = await apiFetch("/v1/rules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rules }),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
  } catch (error) {
    console.error("Failed to save rules:", error);
  }
}

// ─── Env Config ───

async function loadEnvConfig(targetInput, statusEl) {
  const input = targetInput || elements.envInput;
  const status = statusEl || elements.envStatus;
  try {
    const response = await apiFetch("/v1/env");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (input) input.value = data.content || "";
    if (status) status.textContent = data.exists ? "Loaded from .env" : ".env file not found — will create on save";
  } catch (error) {
    console.error("Failed to load env config:", error);
    if (status) status.textContent = "Failed to load .env";
  }
}

async function saveEnvConfig(targetInput, statusEl, btn) {
  // Support both sidebar and modal
  const input = targetInput || elements.envInput;
  const status = statusEl || elements.envStatus;
  const saveBtn = btn || elements.saveEnvButton;
  if (!input) return;
  const content = input.value;

  saveBtn.disabled = true;
  saveBtn.textContent = "Saving & Reloading...";

  try {
    const response = await apiFetch("/v1/env", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content }),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();

    const statusMsg = `✓ Saved & reloaded — Active: ${data.active_provider} | Models: ${data.model_count} | Providers: ${(data.providers || []).join(", ")}`;
    if (status) status.textContent = statusMsg;

    // Sync the other editor
    if (input === elements.envModalInput && elements.envInput) {
      elements.envInput.value = content;
      if (elements.envStatus) elements.envStatus.textContent = statusMsg;
    } else if (input === elements.envInput && elements.envModalInput) {
      elements.envModalInput.value = content;
      if (elements.envModalStatus) elements.envModalStatus.textContent = statusMsg;
    }

    saveBtn.textContent = "Saved ✓";
    await loadModels();

    setTimeout(() => {
      saveBtn.textContent = "Save & Hot Reload";
      saveBtn.disabled = false;
    }, 2000);
  } catch (error) {
    showToast(`Save .env failed: ${error instanceof Error ? error.message : String(error)}`, 4000);
    saveBtn.textContent = "Save & Hot Reload";
    saveBtn.disabled = false;
  }
}

function openEnvModal() {
  // Copy current content from sidebar editor (or load fresh)
  if (elements.envInput && elements.envInput.value) {
    elements.envModalInput.value = elements.envInput.value;
    if (elements.envModalStatus) elements.envModalStatus.textContent = "Synced from sidebar";
  } else {
    loadEnvConfig(elements.envModalInput, elements.envModalStatus);
  }
  elements.envEditorModal?.classList.remove("hidden");
}

function closeEnvModal() {
  // Sync back to sidebar editor
  if (elements.envModalInput && elements.envInput) {
    elements.envInput.value = elements.envModalInput.value;
  }
  elements.envEditorModal?.classList.add("hidden");
}

function getSelectedModel() {
  const value = elements.modelSelect.value?.trim();
  return value || undefined;
}

async function cancelActiveCascade() {
  const cascadeId = state.cascadeId;

  if (!cascadeId) {
    return;
  }

  state.cancelingCascade = true;
  elements.stopButton.disabled = true;

  try {
    const response = await apiFetch(`/v1/cascade/${encodeURIComponent(cascadeId)}/cancel`, {
      method: "POST",
    });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
  } finally {
    state.cancelingCascade = false;
    elements.stopButton.disabled = !state.isStreaming;
    setTimeout(() => {
      processMessageQueue();
    }, 0);
  }
}

function processMessageQueue() {
  if (state.messageQueue.length === 0) return;
  if (state.cancelingCascade) return;

  const nextPrompt = state.messageQueue.shift();
  // Remove "排队中" badge from the already-rendered user message
  const queuedUserMsg = state.messages.find(m => m.role === "user" && m._isQueued && m.content === nextPrompt);
  if (queuedUserMsg) {
    const badge = queuedUserMsg.element.querySelector(".queued-badge");
    if (badge) badge.remove();
    queuedUserMsg._isQueued = false;
  }
  void sendMessage(nextPrompt, false, !queuedUserMsg);
}

// ─── File Attachment Handling ───
function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

function fileToText(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsText(file);
  });
}

async function handleFileSelect(files) {
  for (const file of files) {
    if (file.size > 20 * 1024 * 1024) {
      showToast(`文件 ${file.name} 超过 20MB 限制`);
      continue;
    }
    const isImage = file.type.startsWith("image/");
    let data;
    if (isImage) {
      data = await fileToBase64(file);
    } else {
      data = await fileToText(file);
    }
    state.attachments.push({ name: file.name, type: file.type, isImage, data, size: file.size });
  }
  renderAttachmentPreview();
}

function renderAttachmentPreview() {
  const container = elements.attachmentPreview;
  if (!state.attachments.length) {
    container.classList.add("hidden");
    container.innerHTML = "";
    return;
  }
  container.classList.remove("hidden");
  container.innerHTML = state.attachments.map((att, i) => {
    if (att.isImage) {
      return `<div class="att-item" data-index="${i}">
        <img src="${att.data}" alt="${att.name}" class="att-thumb" />
        <button class="att-remove" onclick="removeAttachment(${i})">&times;</button>
        <span class="att-name">${att.name}</span>
      </div>`;
    }
    return `<div class="att-item att-file" data-index="${i}">
      <span class="att-icon">📄</span>
      <span class="att-name">${att.name}</span>
      <span class="att-size">${(att.size / 1024).toFixed(1)}KB</span>
      <button class="att-remove" onclick="removeAttachment(${i})">&times;</button>
    </div>`;
  }).join("");
}

function removeAttachment(index) {
  state.attachments.splice(index, 1);
  renderAttachmentPreview();
}
// Make removeAttachment globally accessible for onclick
window.removeAttachment = removeAttachment;

function buildMessageContent(promptText, attachments) {
  if (!attachments.length) return promptText;
  const parts = [];
  // Add text prompt
  if (promptText) parts.push({ type: "text", text: promptText });
  // Add each attachment
  for (const att of attachments) {
    if (att.isImage) {
      parts.push({ type: "image_url", image_url: { url: att.data } });
    } else {
      // Wrap text file content as text part
      parts.push({ type: "text", text: `[File: ${att.name}]\n\n${att.data}` });
    }
  }
  return parts;
}

function clearAttachments() {
  state.attachments = [];
  renderAttachmentPreview();
  if (elements.fileInput) elements.fileInput.value = "";
}

async function readSseStream(response, assistantMessage, ownerChatId, options = {}) {
  if (!response.body) {
    throw new Error("Response has no readable stream");
  }

  const batchUi = options.batchUi === true;
  let batchRafId = null;
  const scheduleAssistantSync = () => {
    if (!batchUi) {
      syncAssistantMessage(assistantMessage);
      return;
    }
    if (batchRafId != null) return;
    batchRafId = requestAnimationFrame(() => {
      batchRafId = null;
      syncAssistantMessage(assistantMessage);
    });
  };
  const flushAssistantSync = () => {
    if (batchRafId != null) {
      cancelAnimationFrame(batchRafId);
      batchRafId = null;
    }
    syncAssistantMessage(assistantMessage);
  };

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) {
      break;
    }

    buffer += decoder.decode(value, { stream: true });
    const events = buffer.split("\n\n");
    buffer = events.pop() || "";

    for (const event of events) {
      const dataLines = event
        .split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trim());

      if (dataLines.length === 0) {
        continue;
      }

      const data = dataLines.join("\n");
      if (data === "[DONE]") {
        flushAssistantSync();
        return;
      }

      let payload;
      try {
        payload = JSON.parse(data);
      } catch {
        continue;
      }

      const delta = payload?.choices?.[0]?.delta;
      const cascadeId = typeof payload?.cascade_id === "string" ? payload.cascade_id : null;
      if (cascadeId) {
        // Store on the message for scoped saves
        assistantMessage._cascadeId = cascadeId;
        // Only update global cascadeId if this stream belongs to the active chat
        // (prevents background streams from overwriting the current chat's cascadeId)
        if (!ownerChatId || ownerChatId === state.currentChatId) {
          state.cascadeId = cascadeId;
          updateCascadeIdText();
        }
      }
      const content = typeof delta?.content === "string" ? delta.content : "";
      const replaceContent = typeof delta?.replace_content === "string" ? delta.replace_content : "";
      const plannerStep = delta?.planner_step;
      const toolCall = delta?.tool_call;
      const thought = typeof delta?.thought === "string" ? delta.thought : "";

      if (thought) {
        // Collect ALL chunks; filtering happens at render time on the
        // joined text (isMeaningfulThought was discarding whitespace-only
        // chunks like spaces and newlines, causing gaps in the final text)
        assistantMessage.thoughts.push(thought);
      }
      if (plannerStep) {
        if (typeof plannerStep.content === "string" && plannerStep.content.trim()) {
          // Always use the LATEST planner step content (not accumulate)
          // This prevents showing jumbled intermediate step descriptions
          assistantMessage.plannerContent = plannerStep.content;
        }
        appendAssistantStep(assistantMessage, plannerStep);
      }
      if (toolCall) {
        appendAssistantStep(assistantMessage, toolCall);
        // Detect ask_user_question with interactive options → mark as pending
        if (toolCall.awaitingAnswer && Array.isArray(toolCall.options) && toolCall.options.length > 0) {
          assistantMessage._pendingQuestion = true;
          assistantMessage._pendingQuestionData = { question: toolCall.question, options: toolCall.options };
        }
      }
      if (replaceContent) {
        // replace_content: finish/inform tool sends the full formatted
        // markdown response that should REPLACE any previously streamed text
        // But skip when interactive question card is already showing
        if (!assistantMessage._pendingQuestion) {
          assistantMessage.content = replaceContent;
        }
      } else if (content) {
        assistantMessage.content += content;
      }
      if (content || replaceContent || thought || plannerStep || toolCall) {
        // Remove loading ring once first meaningful response arrives
        const avatar = assistantMessage.element.querySelector(".message-avatar.loading");
        if (avatar) avatar.classList.remove("loading");
      }
      scheduleAssistantSync();
    }
  }
  flushAssistantSync();
}

// ─── Cascade Resume: reconnect to background cascade ─────────────
async function checkCascadeResume(cascadeId) {
  if (!cascadeId || state.isStreaming) return;

  try {
    const statusRes = await apiFetch(`/v1/cascade/${encodeURIComponent(cascadeId)}/status`);
    if (!statusRes.ok) return; // no session found, nothing to resume
    const statusData = await statusRes.json();

    if (statusData.status === "completed") {
      console.log(`[Resume] Hydrating completed cascade ${cascadeId} from trajectory`);
      const currentChatId = state.currentChatId;
      if (currentChatId) {
        await hydrateChatFromCascade(currentChatId, { force: true });
      }
      return;
    }

    if (statusData.status === "running") {
      console.log(`[Resume] Resuming cascade ${cascadeId} (status: ${statusData.status}, chunks: ${statusData.chunkCount})`);
      showToast("🔄 Resuming live cascade...", 2000);

      // Remove the old partial assistant message (if any) — resume replays from the start
      const lastMsg = state.messages[state.messages.length - 1];
      if (lastMsg && lastMsg.role === "assistant" && lastMsg.element) {
        lastMsg.element.remove();
        state.messages.pop();
      }

      // Create a fresh assistant message to receive the full resumed content
      const assistantMessage = appendMessage("assistant", "");
      setStreamingState(true);

      try {
        const resumeRes = await apiFetch(`/v1/cascade/${encodeURIComponent(cascadeId)}/resume`);
        if (!resumeRes.ok) throw new Error(`Resume failed: ${resumeRes.status}`);
        await readSseStream(resumeRes, assistantMessage, state.currentChatId, { batchUi: true });
      } catch (err) {
        console.error("[Resume] Error:", err);
      } finally {
        finalizeAssistantMessage(assistantMessage);
        setStreamingState(false);
        saveCurrentChat();
      }
    }
  } catch (err) {
    console.error("[Resume] Status check failed:", err);
  }
}

async function sendMessage(promptText, notifyFeishu = false, shouldAppendUser = true) {
  // Capture the chatId at the start — so we save to the RIGHT chat even if user switches away
  const ownerChatId = state.currentChatId;

  // Build content with any pending attachments
  const attachments = [...state.attachments];
  const messageContent = buildMessageContent(promptText, attachments);
  clearAttachments();

  // Only append user message if not already rendered (e.g. from queue)
  if (shouldAppendUser) {
    appendMessage("user", promptText, false, attachments);
  }
  const assistantMessage = appendMessage("assistant", "");

  // Immediately persist user message so switching away won't lose it
  saveCurrentChat();
  updateWorkdirUILock();

  // Store the actual multipart content for the API (displayed text stays as promptText)
  const lastUserMsg = state.messages[state.messages.length - 2]; // the user message we just appended

  // Collect currently loaded skills to send with the request
  const activeSkills = state.skills ? state.skills.map(s => s.name) : [];

  const payload = {
    model: getSelectedModel(),
    agent_id: getSelectedAgentId() || undefined,
    messages: state.messages
      .filter((item) => item.role === "user" || item.role === "assistant")
      .filter((item) => item !== assistantMessage)
      .map((item) => ({
        role: item.role,
        content: buildApiContentForMessage(
          item,
          item === lastUserMsg && attachments.length ? messageContent : null,
        ),
      })),
    stream: true,
    cascade_id: state.cascadeId,
    skills: activeSkills,
    workdir: state.workdir || undefined,
    artifacts_mode: state.artifactsMode,
  };

  const abortController = new AbortController();
  state.abortController = abortController;
  setStreamingState(true);

  try {
    const response = await apiFetch("/v1/chat/completions", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
      signal: abortController.signal,
    });

    if (!response.ok) {
      const text = await response.text();
      throw new Error(text || `HTTP ${response.status}`);
    }

    await readSseStream(response, assistantMessage, ownerChatId);
  } catch (error) {
    const isStillActive = state.currentChatId === ownerChatId;
    if (abortController.signal.aborted) {
      // Only show "Generation stopped" if user explicitly clicked Stop on THIS chat
      if (isStillActive) {
        assistantMessage.content = assistantMessage.content || "Generation stopped.";
      }
      // If not active (New Chat was clicked), silently save whatever we have
    } else {
      assistantMessage.content = `Request failed: ${error instanceof Error ? error.message : String(error)}`;
    }
    syncAssistantMessage(assistantMessage);
  } finally {
    finalizeAssistantMessage(assistantMessage);
    const isStillActive = state.currentChatId === ownerChatId;

    // Only update global streaming state if this is still the active chat
    if (isStillActive) {
      state.abortController = null;
      setStreamingState(false);
    }

    // Save results to the ORIGINAL chat
    const ownerChat = state.chatHistory.find(c => c.id === ownerChatId);
    if (ownerChat) {
      ownerChat.cascadeId = assistantMessage._cascadeId || ownerChat.cascadeId;

      if (isStillActive) {
        // Chat is active — state.messages is live, use saveCurrentChat
        saveCurrentChat();
      } else {
        // Chat is in background — save the assistant response directly
        // to the chat's persisted messages (state.messages belongs to another chat now)
        if (!ownerChat.messages) ownerChat.messages = [];
        const lastSaved = ownerChat.messages[ownerChat.messages.length - 1];
        if (lastSaved && lastSaved.role === "assistant") {
          // Update the existing partial assistant message
          lastSaved.content = assistantMessage.content || lastSaved.content;
        } else {
          // Append the completed assistant message
          ownerChat.messages.push({ role: "assistant", content: assistantMessage.content || "" });
        }
        ownerChat.updatedAt = Date.now();
        // Persist to server (saveChatHistory was removed in SQLite migration)
        void apiFetch(`/v1/chats/${encodeURIComponent(ownerChatId)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            title: ownerChat.title || "New chat",
            cascadeId: ownerChat.cascadeId || "",
            agentId: ownerChat.agentId || "",
            createdAt: (ownerChat.createdAt || Date.now()) / 1000,
            updatedAt: ownerChat.updatedAt / 1000,
            messages: ownerChat.messages,
          }),
        }).catch(err => console.error("[Background] PUT failed:", err));
        console.log(`[Background] Saved completed response to chat ${ownerChatId}`);
      }
    }

    // --- Feishu Notification for Scheduled Tasks ---
    if (notifyFeishu) {
      let finalContent = assistantMessage.content || "(No text generated)";

      // If there's planner output but no final response, wrap the planner
      if (!assistantMessage.content && assistantMessage.plannerContent) {
        finalContent = "(Planner only)\n" + assistantMessage.plannerContent;
      }

      // Fetch the Feishu notify API
      apiFetch("/api/feishu/notify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: "🤖 Scheduled Task Completed",
          content: `**Prompt:** ${promptText}\n\n**Result:**\n${finalContent}`
        })
      }).catch(err => console.error("[Schedule] Failed to push task result to Feishu", err));
    }

    // Process queued messages safely
    setTimeout(() => {
      processMessageQueue();
    }, 0);
  }
}

function showQueueNotification(text) {
  const toast = document.createElement("div");
  toast.className = "queue-toast";
  toast.textContent = `📋 Queued: ${text.length > 30 ? text.slice(0, 30) + "…" : text}`;
  document.body.appendChild(toast);
  requestAnimationFrame(() => toast.classList.add("show"));
  setTimeout(() => {
    toast.classList.remove("show");
    setTimeout(() => toast.remove(), 300);
  }, 2000);
}

function handleSubmit(event) {
  event.preventDefault();
  const promptText = elements.promptInput.value.trim();
  if (!promptText) {
    return;
  }
  elements.promptInput.value = "";
  autoResizeTextarea();
  if (state.isStreaming) {
    // Queue the message if currently streaming
    state.messageQueue.push(promptText);

    // Immediately render the queued message in chat so user sees it
    removeEmptyState();
    const queuedMsg = appendMessage("user", promptText);
    // Add queued badge to the message bubble
    const bubble = queuedMsg.element.querySelector(".message-bubble");
    if (bubble) {
      const badge = document.createElement("span");
      badge.className = "queued-badge";
      badge.textContent = "排队中";
      bubble.appendChild(badge);
    }
    queuedMsg._isQueued = true;
    scrollToBottom();
    saveCurrentChat();

    // Show a brief toast as well
    showQueueNotification(promptText);
    return;
  }
  void sendMessage(promptText);
}

function handleSuggestionClick(event) {
  const target = event.target instanceof Element ? event.target.closest("[data-prompt]") : null;
  if (!target) {
    return;
  }
  const prompt = target.getAttribute("data-prompt");
  if (!prompt) {
    return;
  }
  elements.promptInput.value = prompt;
  autoResizeTextarea();
  elements.promptInput.focus();
}

elements.composerForm?.addEventListener("submit", handleSubmit);

// ─── Attachment event listeners ───
if (elements.attachButton) {
  elements.attachButton?.addEventListener("click", () => elements.fileInput.click());
}
if (elements.fileInput) {
  elements.fileInput?.addEventListener("change", (e) => {
    if (e.target.files.length) handleFileSelect(e.target.files);
    e.target.value = ""; // reset so same file can be re-selected
  });
}

// ─── Workdir Picker ───
async function fetchDefaultWorkdir() {
  try {
    const res = await apiFetch(`/v1/browse-dir`);
    if (!res.ok) return;
    const data = await res.json();
    if (!state.workdir) {
      state.workdir = data.current;
      elements.workdirCurrentPath.textContent = data.current;
    }
  } catch (e) {
    console.error("fetchDefaultWorkdir error", e);
  }
}

async function browseDir(path) {
  try {
    const qs = path ? `?path=${encodeURIComponent(path)}` : "";
    const res = await apiFetch(`/v1/browse-dir${qs}`);
    if (!res.ok) return;
    const data = await res.json();
    state.workdirBrowsePath = data.current;
    // Render breadcrumb
    const parts = data.current.split("/").filter(Boolean);
    let crumb = "/" + parts.slice(-2).join("/");
    if (parts.length > 2) crumb = "…" + crumb;
    elements.workdirBreadcrumb.textContent = crumb;
    elements.workdirBreadcrumb.title = data.current;
    // Render dir list
    if (data.dirs.length === 0) {
      elements.workdirDirList.innerHTML = '<div class="workdir-empty">无子目录</div>';
    } else {
      elements.workdirDirList.innerHTML = data.dirs.map(d =>
        `<div class="workdir-dir-item" data-path="${d.path.replace(/"/g, '&quot;')}" title="${d.path.replace(/"/g, '&quot;')}">
          <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>
          <span>${d.name}</span>
        </div>`
      ).join("");
    }
    // Wire up click to drill into subdirectory
    elements.workdirDirList.querySelectorAll(".workdir-dir-item").forEach(item => {
      item?.addEventListener("click", () => browseDir(item.dataset.path));
    });
    // Wire up parent button
    elements.workdirUpBtn.onclick = () => { if (data.parent) browseDir(data.parent); };
  } catch (e) {
    console.error("browseDir error:", e);
  }
}

function updateWorkdirUILock() {
  const hasMessages = state.messages.filter(m => m.role === "user").length > 0;
  if (hasMessages) {
    elements.workdirButton.classList.add("locked");
    elements.workdirButton.title = "开始对话后不可修改工作目录";
  } else {
    elements.workdirButton.classList.remove("locked");
    elements.workdirButton.title = "配置工作项目";
  }
}

function toggleWorkdirDropdown() {
  // Lock dropdown after chat starts
  if (state.messages.filter(m => m.role === "user").length > 0) return;

  const dd = elements.workdirDropdown;
  if (dd.classList.contains("hidden")) {
    dd.classList.remove("hidden");
    elements.workdirViewInfo.classList.remove("hidden");
    elements.workdirViewBrowse.classList.add("hidden");
    if (!state.workdir) fetchDefaultWorkdir();
    else elements.workdirCurrentPath.textContent = state.workdir;
  } else {
    dd.classList.add("hidden");
  }
}

function selectWorkdir() {
  state.workdir = state.workdirBrowsePath;
  elements.workdirCurrentPath.textContent = state.workdir;
  // Go back to Info view
  elements.workdirViewBrowse.classList.add("hidden");
  elements.workdirViewInfo.classList.remove("hidden");
}

if (elements.workdirButton) {
  elements.workdirButton?.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleWorkdirDropdown();
  });
}
if (elements.workdirRefreshBtn) {
  elements.workdirRefreshBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    fetchDefaultWorkdir();
  });
}
if (elements.workdirOpenBrowseBtn) {
  elements.workdirOpenBrowseBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    elements.workdirViewInfo.classList.add("hidden");
    elements.workdirViewBrowse.classList.remove("hidden");
    browseDir(state.workdir || "");
  });
}
if (elements.workdirSelectBtn) {
  elements.workdirSelectBtn?.addEventListener("click", (e) => { e.stopPropagation(); selectWorkdir(); });
}
if (elements.workdirCancelBtn) {
  elements.workdirCancelBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    elements.workdirViewBrowse.classList.add("hidden");
    elements.workdirViewInfo.classList.remove("hidden");
  });
}
if (elements.workdirArtifactsToggle) {
  elements.workdirArtifactsToggle?.addEventListener("change", (e) => {
    state.artifactsMode = e.target.checked;
  });
}
// Close workdir dropdown when clicking outside
document?.addEventListener("click", (e) => {
  if (elements.workdirDropdown && !elements.workdirDropdown.classList.contains("hidden")) {
    const wrapper = elements.workdirDropdown.closest(".workdir-picker-wrapper");
    if (wrapper && !wrapper.contains(e.target)) {
      elements.workdirDropdown.classList.add("hidden");
    }
  }
});

// Drag-and-drop support
elements.composerForm?.addEventListener("dragover", (e) => {
  e.preventDefault();
  elements.composerForm.classList.add("drag-over");
});
elements.composerForm?.addEventListener("dragleave", () => {
  elements.composerForm.classList.remove("drag-over");
});
elements.composerForm?.addEventListener("drop", (e) => {
  e.preventDefault();
  elements.composerForm.classList.remove("drag-over");
  if (e.dataTransfer.files.length) handleFileSelect(e.dataTransfer.files);
});

// Paste image support (Ctrl+V)
elements.promptInput?.addEventListener("paste", (e) => {
  const items = e.clipboardData?.items;
  if (!items) return;
  const imageFiles = [];
  for (const item of items) {
    if (item.type.startsWith("image/")) {
      const file = item.getAsFile();
      if (file) imageFiles.push(file);
    }
  }
  if (imageFiles.length) handleFileSelect(imageFiles);
});
elements.promptInput?.addEventListener("input", autoResizeTextarea);
elements.modelSelect?.addEventListener("change", () => {
  storeSelectedModel(elements.modelSelect.value);
  syncSelectedModelUI();
});
elements.chatMessages?.addEventListener("click", handleSuggestionClick);

elements.promptInput?.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    elements.composerForm.requestSubmit();
  }
});

elements.stopButton?.addEventListener("click", () => {
  if (state.abortController) {
    state.abortController.abort();
  }
  void cancelActiveCascade();
});

elements.newChatButton?.addEventListener("click", () => {
  resetConversation();
});
elements.newAgentButton?.addEventListener("click", () => {
  setSidebarSection(0);
  openAgentProfileModal();
});
elements.manageAgentsButton?.addEventListener("click", async () => {
  setSidebarSection(0);
  await loadAgentProfiles();
  openManageAgentsModal();
});

// Removing legacy refreshModelsButton click handler

// Model dropdown controls
elements.modelPickerTrigger?.addEventListener("click", (e) => {
  e.stopPropagation();
  toggleModelDropdown();
});

elements.modelSearchInput?.addEventListener("input", (e) => {
  renderDropdownItems(e.target.value);
});

// Prevent dropdown close when typing in search
elements.modelSearchInput?.addEventListener("click", (e) => {
  e.stopPropagation();
});

// Agent dropdown controls
elements.agentPickerTrigger?.addEventListener("click", (e) => {
  e.stopPropagation();
  toggleAgentDropdown();
});

elements.agentSearchInput?.addEventListener("input", (e) => {
  renderAgentDropdownItems(e.target.value);
});

elements.agentSearchInput?.addEventListener("click", (e) => {
  e.stopPropagation();
});

elements.saveSettingsButton?.addEventListener("click", async () => {
  await saveConfig();
});

elements.refreshSkillsButton?.addEventListener("click", loadSkills);
elements.skillSelect?.addEventListener("change", selectSkill);
elements.saveSkillButton?.addEventListener("click", saveSkill);
elements.deleteSkillButton?.addEventListener("click", deleteSkill);
elements.createSkillButton?.addEventListener("click", prepareCreateSkill);

const closeSkillModal = () => {
  elements.skillEditorModal.classList.add("hidden");
  elements.skillSelect.value = "";
};
elements.closeSkillModalButton?.addEventListener("click", closeSkillModal);
elements.cancelSkillButton?.addEventListener("click", closeSkillModal);

// Settings toggle: click to open, click again to close
elements.settingsToggleButton?.addEventListener("click", () => {
  elements.settingsPanel?.classList.toggle("open");
});

elements.closeSettingsButton?.addEventListener("click", () => {
  elements.settingsPanel?.classList.remove("open");
});

// Settings tab switching
document.querySelectorAll(".settings-tab").forEach(tab => {
  tab?.addEventListener("click", () => {
    document.querySelectorAll(".settings-tab").forEach(t => t.classList.remove("active"));
    document.querySelectorAll(".settings-tab-panel").forEach(p => p.classList.remove("active"));
    tab.classList.add("active");
    const targetId = `settings-tab-${tab.dataset.tab}`;
    document.getElementById(targetId)?.classList.add("active");
    // Lazy-load env content when switching to the env tab
    if (tab.dataset.tab === "env" && elements.envInput && !elements.envInput.value) {
      loadEnvConfig();
    }
  });
});

// Env save & reload
elements.saveEnvButton?.addEventListener("click", () => saveEnvConfig());
elements.reloadEnvButton?.addEventListener("click", () => loadEnvConfig());

// Env expand → modal
elements.expandEnvButton?.addEventListener("click", openEnvModal);
elements.closeEnvModal?.addEventListener("click", closeEnvModal);
elements.cancelEnvModal?.addEventListener("click", closeEnvModal);
elements.saveEnvModal?.addEventListener("click", () => saveEnvConfig(elements.envModalInput, elements.envModalStatus, elements.saveEnvModal));
elements.reloadEnvModalButton?.addEventListener("click", () => loadEnvConfig(elements.envModalInput, elements.envModalStatus));

elements.closeAgentModalButton?.addEventListener("click", closeAgentProfileModal);
elements.cancelAgentModalButton?.addEventListener("click", closeAgentProfileModal);
elements.saveAgentModalButton?.addEventListener("click", saveAgentProfile);
elements.deleteAgentButton?.addEventListener("click", deleteAgentProfile);
elements.closeManageAgentsModalButton?.addEventListener("click", closeManageAgentsModal);
elements.cancelManageAgentsModalButton?.addEventListener("click", closeManageAgentsModal);
elements.agentNameInput?.addEventListener("input", clearSelectedAgentTemplate);
elements.agentTagsInput?.addEventListener("input", clearSelectedAgentTemplate);
elements.agentRolePromptInput?.addEventListener("input", clearSelectedAgentTemplate);
elements.agentModelSelect?.addEventListener("change", clearSelectedAgentTemplate);
elements.agentResetPromptButton?.addEventListener("click", () => {
  const template = getAgentTemplateById(state.selectedAgentTemplateId);
  if (!template) return;
  if (elements.agentRolePromptInput) {
    elements.agentRolePromptInput.value = template.role_prompt;
  }
});
// ─── Agent Profiles ─────────────────────────────────────

function renderAgentModelOptions(selectedModel = "") {
  if (!elements.agentModelSelect) return;
  const models = Array.isArray(state.models) ? state.models : [];
  const fallbackOption = '<option value="">Use default model</option>';
  const hasSelectedModel = selectedModel
    ? models.some(model => (model?.model_uid || model?.id || "") === selectedModel)
    : false;
  const legacySelectedModel = !hasSelectedModel && selectedModel
    ? `<option value="${escapeHtml(selectedModel)}" selected>${escapeHtml(selectedModel)} (legacy)</option>`
    : "";
  const options = models.map(model => {
    const id = model?.model_uid || model?.id || "";
    const label = model?.label || id || "Unnamed model";
    const selected = id === selectedModel ? " selected" : "";
    return `<option value="${escapeHtml(id)}"${selected}>${escapeHtml(label)}</option>`;
  }).join("");
  elements.agentModelSelect.innerHTML = fallbackOption + legacySelectedModel + options;
  if (!selectedModel) {
    elements.agentModelSelect.value = "";
  }
}

function normalizeAgentTags(tags) {
  if (!Array.isArray(tags)) return [];
  return tags.map(tag => String(tag || "").trim()).filter(Boolean);
}

function parseAgentTagsInput(raw) {
  return String(raw || "")
    .split(",")
    .map(tag => tag.trim())
    .filter(Boolean);
}

function getAgentAvatar(profile) {
  return (profile?.avatar || profile?.metadata?.avatar || "").trim() || "🤖";
}

function getAgentTemplateById(templateId) {
  return AGENT_TEMPLATES.find(template => template.id === templateId) || null;
}

function getAvatarPreset(avatar) {
  return AGENT_AVATAR_PRESETS.find((item) => item.value === avatar) || null;
}

function getAvatarCategory(avatar) {
  return getAvatarPreset(avatar)?.category || "symbols";
}

function getAgentTemplateCategory(templateOrId) {
  const templateId = typeof templateOrId === "string" ? templateOrId : templateOrId?.id;
  return AGENT_TEMPLATE_CATEGORY_BY_ID[templateId] || "role";
}

function normalizeAgentTemplateTags(tags) {
  return normalizeAgentTags(tags).join("|");
}

function findMatchingAgentTemplate(profile) {
  if (!profile) return null;
  const avatar = getAgentAvatar(profile);
  const name = String(profile.name || "").trim();
  const model = String(profile.model || "").trim();
  const rolePrompt = String(profile.role_prompt || "").trim();
  const tags = normalizeAgentTemplateTags(profile.tags);
  return AGENT_TEMPLATES.find((template) =>
    template.avatar === avatar
    && template.name === name
    && String(template.model || "").trim() === model
    && String(template.role_prompt || "").trim() === rolePrompt
    && normalizeAgentTemplateTags(template.tags) === tags
  )?.id || null;
}

function renderAgentTemplateTabs() {
  if (!elements.agentTemplateTabs) return;
  elements.agentTemplateTabs.innerHTML = AGENT_TEMPLATE_CATEGORIES.map((category) => {
    const count = AGENT_TEMPLATES.filter((template) => getAgentTemplateCategory(template) === category.id).length;
    return `
      <button
        type="button"
        class="agent-template-tab${category.id === state.activeAgentTemplateCategory ? " is-active" : ""}"
        data-agent-template-category="${escapeHtml(category.id)}"
      >${escapeHtml(category.label)} (${count})</button>
    `;
  }).join("");
  elements.agentTemplateTabs.querySelectorAll("[data-agent-template-category]").forEach((button) => {
    button?.addEventListener("click", () => {
      state.activeAgentTemplateCategory = button.dataset.agentTemplateCategory || "role";
      renderAgentTemplateTabs();
      renderAgentTemplateList();
    });
  });
}

function syncAgentPromptControls() {
  const template = getAgentTemplateById(state.selectedAgentTemplateId);
  if (elements.agentResetPromptButton) {
    elements.agentResetPromptButton.style.display = template ? "" : "none";
  }
}

function renderAgentTemplateList() {
  if (!elements.agentTemplateList) return;
  const visibleTemplates = AGENT_TEMPLATES.filter(
    (template) => getAgentTemplateCategory(template) === state.activeAgentTemplateCategory
  );
  elements.agentTemplateList.innerHTML = visibleTemplates.map((template) => `
    <button
      type="button"
      class="agent-template-card${template.id === state.selectedAgentTemplateId ? " is-selected" : ""}"
      data-agent-template="${escapeHtml(template.id)}"
    >
      <div class="agent-template-card-top">
        <span class="agent-template-card-avatar">${escapeHtml(template.avatar)}</span>
        <div>
          <div class="agent-template-card-title">${escapeHtml(template.name)}</div>
          <div class="agent-template-card-meta">${escapeHtml(template.model || "Default model")}</div>
        </div>
      </div>
      <div class="agent-template-card-summary">${escapeHtml(template.summary)}</div>
      <div class="agent-template-card-tags">
        ${template.tags.map(tag => `<span class="agent-tag">${escapeHtml(tag)}</span>`).join("")}
      </div>
    </button>
  `).join("");
  elements.agentTemplateList.querySelectorAll("[data-agent-template]").forEach((button) => {
    button?.addEventListener("click", () => {
      applyAgentTemplate(button.dataset.agentTemplate || "");
    });
  });
}

function clearSelectedAgentTemplate() {
  if (!state.selectedAgentTemplateId) return;
  state.selectedAgentTemplateId = null;
  renderAgentTemplateList();
  syncAgentPromptControls();
}

function renderAgentAvatarTabs() {
  if (!elements.agentAvatarTabs) return;
  elements.agentAvatarTabs.innerHTML = AGENT_AVATAR_CATEGORIES.map((category) => {
    const count = AGENT_AVATAR_PRESETS.filter((item) => item.category === category.id).length;
    return `
      <button
        type="button"
        class="agent-template-tab${category.id === state.activeAgentAvatarCategory ? " is-active" : ""}"
        data-agent-avatar-category="${escapeHtml(category.id)}"
      >${escapeHtml(category.label)} (${count})</button>
    `;
  }).join("");
  elements.agentAvatarTabs.querySelectorAll("[data-agent-avatar-category]").forEach((button) => {
    button?.addEventListener("click", () => {
      state.activeAgentAvatarCategory = button.dataset.agentAvatarCategory || "symbols";
      renderAgentAvatarTabs();
      renderAgentAvatarPicker(state.selectedAgentAvatar);
    });
  });
}

function renderAgentAvatarPicker(selectedAvatar = "🤖") {
  if (!elements.agentAvatarPicker) return;
  const normalized = selectedAvatar || "🤖";
  const selectedPreset = getAvatarPreset(normalized);
  const visiblePresets = AGENT_AVATAR_PRESETS.filter(
    (item) => item.category === state.activeAgentAvatarCategory
  );
  const currentPreset = selectedPreset || {
    value: normalized,
    label: "Current",
    category: state.activeAgentAvatarCategory,
  };
  const presets = (!selectedPreset && !visiblePresets.some((item) => item.value === normalized))
    ? [currentPreset, ...visiblePresets]
    : visiblePresets;
  elements.agentAvatarPicker.innerHTML = presets.map((item) => `
    <button
      type="button"
      class="agent-avatar-option${item.value === normalized ? " is-selected" : ""}"
      data-agent-avatar="${escapeHtml(item.value)}"
      title="${escapeHtml(item.label)}"
    >${escapeHtml(item.value)}<span class="agent-avatar-option-label">${escapeHtml(item.label)}</span></button>
  `).join("");
  elements.agentAvatarPicker.querySelectorAll("[data-agent-avatar]").forEach((button) => {
    button?.addEventListener("click", () => {
      state.selectedAgentAvatar = button.dataset.agentAvatar || "🤖";
      state.activeAgentAvatarCategory = getAvatarCategory(state.selectedAgentAvatar);
      clearSelectedAgentTemplate();
      renderAgentAvatarTabs();
      renderAgentAvatarPicker(state.selectedAgentAvatar);
    });
  });
}

function applyAgentTemplate(templateId) {
  const template = getAgentTemplateById(templateId);
  if (!template) return;
  state.selectedAgentTemplateId = template.id;
  state.activeAgentTemplateCategory = getAgentTemplateCategory(template);
  state.selectedAgentAvatar = template.avatar;
  state.activeAgentAvatarCategory = getAvatarCategory(template.avatar);
  if (elements.agentNameInput) elements.agentNameInput.value = template.name;
  if (elements.agentTagsInput) elements.agentTagsInput.value = template.tags.join(", ");
  if (elements.agentRolePromptInput) elements.agentRolePromptInput.value = template.role_prompt;
  renderAgentModelOptions(template.model || "");
  renderAgentAvatarPicker(state.selectedAgentAvatar);
  renderAgentTemplateTabs();
  renderAgentAvatarTabs();
  renderAgentTemplateList();
  syncAgentPromptControls();
}

async function loadAgentProfiles() {
  try {
    const res = await apiFetch("/v1/agent-profiles");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.agentProfiles = Array.isArray(data.profiles) ? data.profiles : [];
  } catch (error) {
    console.error("Failed to load agent profiles:", error);
    state.agentProfiles = [];
  }
  renderAgentList();
  renderManageAgentsList();
  // Restore agent selection that may have been set before profiles were loaded
  if (state.selectedAgentId) {
    selectAgent(state.selectedAgentId);
  } else {
    syncSelectedAgentUI();
  }
}

function renderAgentList() {
  // Agent profiles are now accessed via the top-level New Agent flow.
}

function renderManageAgentsList() {
  if (!elements.manageAgentsList) return;
  elements.manageAgentsList.innerHTML = "";
  if (!state.agentProfiles.length) {
    const empty = document.createElement("div");
    empty.className = "chat-history-empty";
    empty.textContent = "No agents yet";
    elements.manageAgentsList.appendChild(empty);
    return;
  }
  for (const profile of state.agentProfiles) {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "manage-agent-item";
    const tags = normalizeAgentTags(profile.tags);
    item.innerHTML = `
      <div class="agent-list-avatar">${escapeHtml(getAgentAvatar(profile))}</div>
      <div class="manage-agent-main">
        <div class="manage-agent-title-row">
          <div class="manage-agent-title">${escapeHtml(profile.name || "Unnamed Agent")}</div>
          <div class="manage-agent-model">${escapeHtml(profile.model || "Default model")}</div>
        </div>
        ${tags.length ? `<div class="agent-list-tags">${tags.map(tag => `<span class="agent-tag">${escapeHtml(tag)}</span>`).join("")}</div>` : ""}
        <div class="manage-agent-role">${escapeHtml(profile.role_prompt || "No role prompt configured.")}</div>
      </div>
    `;
    item?.addEventListener("click", () => {
      closeManageAgentsModal();
      openAgentProfileModal(profile);
    });
    elements.manageAgentsList.appendChild(item);
  }
}

function openManageAgentsModal() {
  renderManageAgentsList();
  elements.manageAgentsModal?.classList.remove("hidden");
}

function closeManageAgentsModal() {
  elements.manageAgentsModal?.classList.add("hidden");
}

function openAgentProfileModal(profile = null) {
  state.editingAgentProfileId = profile?.agent_id || null;
  state.selectedAgentAvatar = getAgentAvatar(profile);
  state.selectedAgentTemplateId = findMatchingAgentTemplate(profile);
  state.activeAgentTemplateCategory = state.selectedAgentTemplateId
    ? getAgentTemplateCategory(state.selectedAgentTemplateId)
    : "role";
  state.activeAgentAvatarCategory = getAvatarCategory(state.selectedAgentAvatar);
  if (elements.agentModalTitle) {
    elements.agentModalTitle.textContent = profile ? "Edit Agent" : "New Agent";
  }
  if (elements.agentNameInput) elements.agentNameInput.value = profile?.name || "";
  if (elements.agentTagsInput) elements.agentTagsInput.value = normalizeAgentTags(profile?.tags).join(", ");
  if (elements.agentRolePromptInput) elements.agentRolePromptInput.value = profile?.role_prompt || "";
  if (elements.agentToolSetSelect) {
    elements.agentToolSetSelect.value = profile?.tool_set || "";
  }
  renderAgentModelOptions(profile?.model || "");
  renderAgentTemplateTabs();
  renderAgentAvatarTabs();
  renderAgentTemplateList();
  renderAgentAvatarPicker(state.selectedAgentAvatar);
  renderAgentCapabilities(profile);
  syncAgentPromptControls();
  if (elements.deleteAgentButton) {
    elements.deleteAgentButton.style.display = profile ? "" : "none";
  }
  elements.agentProfileModal?.classList.remove("hidden");
}

function closeAgentProfileModal() {
  elements.agentProfileModal?.classList.add("hidden");
  state.editingAgentProfileId = null;
  state.selectedAgentTemplateId = null;
  state.activeAgentTemplateCategory = "role";
  state.activeAgentAvatarCategory = "symbols";
}

function renderAgentCapabilities(profile) {
  if (!elements.agentToolsContainer || !elements.agentSkillsContainer) return;

  const allowedTools = Array.isArray(profile?.allowed_tools) ? profile.allowed_tools : [];
  const selectedSkills = Array.isArray(profile?.skills) ? profile.skills : [];

  // If empty or explicitly "*" or "__all__", it means all tools are allowed (backward compatibility)
  const hasNoRestrictions = allowedTools.length === 0 || allowedTools.includes("*") || allowedTools.includes("__all__");
  const hasNoTools = allowedTools.includes("__none__");

  // Render Tools
  elements.agentToolsContainer.innerHTML = "";
  if (state.tools && state.tools.length > 0) {
    const ALWAYS_AVAILABLE = ["ask_user_question", "finish", "inform"];
    const renderedTools = new Set();
    const groups = state.toolGroups || {};

    const renderGroup = (groupName, toolList, isOpen = false) => {
      const validTools = toolList.filter(t => !ALWAYS_AVAILABLE.includes(t));
      if (validTools.length === 0) return;

      const details = document.createElement("details");
      details.className = "tool-group-details";
      if (isOpen) details.open = true;

      const summary = document.createElement("summary");
      summary.textContent = `${groupName} (${validTools.length})`;
      details.appendChild(summary);

      const content = document.createElement("div");
      content.className = "tool-group-content";

      validTools.forEach(toolName => {
        renderedTools.add(toolName);
        let isChecked = false;
        if (!hasNoTools) {
          isChecked = hasNoRestrictions || allowedTools.includes(toolName);
        }

        const id = `agent-tool-${toolName}`;
        const item = document.createElement("div");
        item.className = "agent-capability-item";

        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.id = id;
        checkbox.value = toolName;
        if (isChecked) checkbox.checked = true;

        const label = document.createElement("label");
        label.htmlFor = id;
        label.textContent = toolName;

        item.appendChild(checkbox);
        item.appendChild(label);
        content.appendChild(item);
      });
      details.appendChild(content);
      elements.agentToolsContainer.appendChild(details);
    };

    for (const [groupName, tools] of Object.entries(groups)) {
      // By default map "Agent 核心", "记忆" to closed to avoid clutter. "文件操作", "搜索" open.
      const isOpen = !["Agent 核心", "记忆", "终端"].includes(groupName);
      renderGroup(groupName, tools, isOpen);
    }

    const uncategorized = state.tools.filter(t => !renderedTools.has(t) && !ALWAYS_AVAILABLE.includes(t));
    if (uncategorized.length > 0) {
      renderGroup("其他组件", uncategorized, false);
    }
  } else {
    elements.agentToolsContainer.innerHTML = `<span class="status-hint">No tools available</span>`;
  }

  // Render Skills
  elements.agentSkillsContainer.innerHTML = "";
  if (state.skills && state.skills.length > 0) {
    state.skills.forEach(skill => {
      const isChecked = selectedSkills.includes(skill.name);
      const id = `agent-skill-${skill.name}`;

      const item = document.createElement("div");
      item.className = "agent-capability-item";

      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.id = id;
      checkbox.value = skill.name;
      if (isChecked) checkbox.checked = true;

      const label = document.createElement("label");
      label.htmlFor = id;
      label.textContent = skill.name;

      item.appendChild(checkbox);
      item.appendChild(label);
      elements.agentSkillsContainer.appendChild(item);
    });
  } else {
    elements.agentSkillsContainer.innerHTML = `<span class="status-hint">No custom skills created yet</span>`;
  }
}

async function saveAgentProfile() {
  const avatar = state.selectedAgentAvatar || "🤖";
  const name = elements.agentNameInput?.value.trim();
  const tags = parseAgentTagsInput(elements.agentTagsInput?.value || "");
  const role_prompt = elements.agentRolePromptInput?.value.trim() || "";
  const model = elements.agentModelSelect?.value || "";
  if (!name) {
    showToast("Agent name is required");
    return;
  }

  let selectedTools = Array.from(elements.agentToolsContainer?.querySelectorAll('input:checked') || [])
    .map(input => input.value);
  const selectedSkills = Array.from(elements.agentSkillsContainer?.querySelectorAll('input:checked') || [])
    .map(input => input.value);

  // Compress payload for tools:
  if (state.tools) {
    const ALWAYS_AVAILABLE = ["ask_user_question", "finish", "inform"];
    const visibleToolsCount = state.tools.filter(t => !ALWAYS_AVAILABLE.includes(t)).length;

    if (selectedTools.length === visibleToolsCount) {
      selectedTools = []; // empty means "all tools"
    } else if (selectedTools.length === 0) {
      selectedTools = ["__none__"]; // special token for "no tools"
    }
  }

  const tool_set = elements.agentToolSetSelect?.value || "";
  const payload = {
    name,
    avatar,
    tags,
    role_prompt,
    model: model === "default" ? null : model,
    tool_set,
    allowed_tools: selectedTools,
    skills: selectedSkills
  };

  const editingId = state.editingAgentProfileId;
  const url = editingId ? `/v1/agent-profiles/${encodeURIComponent(editingId)}` : "/v1/agent-profiles";
  const method = editingId ? "PUT" : "POST";
  try {
    const res = await apiFetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    await loadAgentProfiles();
    closeAgentProfileModal();
    showToast(editingId ? "Agent updated" : "Agent created");
  } catch (error) {
    console.error("Failed to save agent profile:", error);
    showToast("Failed to save agent");
  }
}

async function deleteAgentProfile() {
  const editingId = state.editingAgentProfileId;
  if (!editingId) return;
  const confirmed = await showConfirm("确定要删除这个 Agent 吗？");
  if (!confirmed) return;
  try {
    const res = await apiFetch(`/v1/agent-profiles/${encodeURIComponent(editingId)}`, {
      method: "DELETE",
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    await loadAgentProfiles();
    closeAgentProfileModal();
    showToast("Agent deleted");
  } catch (error) {
    console.error("Failed to delete agent profile:", error);
    showToast("Failed to delete agent");
  }
}

// Cascade ID double-click to copy
elements.cascadeIdText?.addEventListener("dblclick", () => {
  const text = state.cascadeId;
  if (!text || text === "-") return;
  navigator.clipboard.writeText(text).then(() => {
    showToast("Cascade ID copied ✓");
  }).catch(() => {
    // Fallback for no clipboard API
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    showToast("Cascade ID copied ✓");
  });
});

function setSidebarSection(_idx) {
  const chatList = document.querySelector("#chat-history-list");
  if (chatList) chatList.style.display = "flex";
}


autoResizeTextarea();
// Bootstrap: load chat history from server, then restore last chat.
// Also kick off all other async loaders in parallel.
void (async () => {
  // Start non-chat loaders immediately (they don't depend on chat history)
  const bgLoaders = Promise.all([
    checkHealth(), loadModels(), loadConfig(), loadMcpConfig(),
    loadTools(), loadSkills(), loadAgentProfiles(),
    loadCustomPromptCards().then(() => {
      const emptyState = elements.chatMessages.querySelector(".empty-state");
      if (emptyState) {
        elements.chatMessages.innerHTML = getEmptyStateMarkup();
        bindChipEvents();
      }
    }),
  ]);

  // Load chat history from server
  try {
    await loadChatHistory();
    if (state.chatHistory.length > 0) {
      switchToChat(state.chatHistory[0].id);
    } else {
      resetConversation();
    }
  } catch (err) {
    console.error("[Bootstrap] Failed to restore chat history:", err);
    state.chatHistory = [];
    try {
      resetConversation();
    } catch (resetErr) {
      console.error("[Bootstrap] resetConversation failed:", resetErr);
      state.messages = [];
      state.cascadeId = null;
      state.messageQueue = [];
      elements.chatMessages.innerHTML = getEmptyStateMarkup();
      bindChipEvents();
      updateCascadeIdText();
      setStreamingState(false);
    }
  }

  await bgLoaders;
})();

// ── HTML Utility ──
function escapeHtml(str) {
  const d = document.createElement("div");
  d.textContent = str;
  return d.innerHTML;
}

// ════════════════════════════════════════════════════
// ─── Schedule Module (Server-Side API) ─────────────
// ════════════════════════════════════════════════════

// ── State ──
state.schedules = [];
state.editingScheduleId = null;

// ── DOM refs ──
const scheduleEls = {
  panel: document.querySelector("#schedule-panel"),
  closeBtn: document.querySelector("#close-schedule-panel"),
  list: document.querySelector("#schedule-list"),
  newBtn: document.querySelector("#new-schedule-button"),
  modal: document.querySelector("#schedule-modal"),
  modalTitle: document.querySelector("#schedule-modal-title"),
  closeModal: document.querySelector("#close-schedule-modal"),
  titleInput: document.querySelector("#schedule-title-input"),
  timeInput: document.querySelector("#schedule-time-input"),
  dateInput: document.querySelector("#schedule-date-input"),
  repeatSelect: document.querySelector("#schedule-repeat-select"),
  promptInput: document.querySelector("#schedule-prompt-input"),
  promptGroup: document.querySelector("#schedule-prompt-group"),
  saveBtn: document.querySelector("#save-schedule-button"),
  cancelBtn: document.querySelector("#cancel-schedule-button"),
  deleteBtn: document.querySelector("#delete-schedule-button"),
  typeBtns: document.querySelectorAll(".type-btn"),
  navBtn: document.querySelector("#nav-scheduled"),
  // New: schedule kind controls
  kindBtns: document.querySelectorAll(".kind-btn"),
  simpleFields: document.querySelector("#schedule-simple-fields"),
  cronFields: document.querySelector("#schedule-cron-fields"),
  cronInput: document.querySelector("#schedule-cron-input"),
  everyFields: document.querySelector("#schedule-every-fields"),
  everyInput: document.querySelector("#schedule-every-input"),
  everyUnit: document.querySelector("#schedule-every-unit"),
  atFields: document.querySelector("#schedule-at-fields"),
  atInput: document.querySelector("#schedule-at-input"),
};

// ── Server-side persistence ──
async function loadSchedules() {
  try {
    const res = await apiFetch("/v1/schedules");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.schedules = Array.isArray(data.schedules) ? data.schedules : [];
  } catch (err) {
    console.error("[Schedule] Failed to load from server:", err);
    state.schedules = [];
  }
  renderScheduleList();
}

// ── Panel toggle ──
function toggleSchedulePanel() {
  const isOpen = scheduleEls.panel.classList.contains("open");
  if (isOpen) {
    scheduleEls.panel.classList.remove("open");
  } else {
    elements.settingsPanel?.classList.remove("open");
    scheduleEls.panel.classList.add("open");
    loadSchedules();
  }
}

// ── Render list ──
function renderScheduleList() {
  const list = scheduleEls.list;
  if (state.schedules.length === 0) {
    list.innerHTML = '<div class="schedule-empty">No schedules yet. Click below to create one.</div>';
    return;
  }
  const repeatLabels = { once: "Once", daily: "Daily", weekdays: "Mon-Fri", weekly: "Weekly" };
  list.innerHTML = state.schedules.map(s => {
    const badgeClass = s.type === "task" ? "task-badge" : "reminder-badge";
    const badgeLabel = s.type === "task" ? "TASK" : "REMINDER";
    const icon = s.type === "task" ? "🤖" : "🔔";
    const disabledClass = s.enabled ? "" : " disabled";
    const checked = s.enabled ? "checked" : "";
    // Smart meta based on schedule_kind
    const kind = s.schedule_kind || "simple";
    let metaStr = "";
    if (kind === "cron") {
      metaStr = `⏲ <code>${escapeHtml(s.cron_expr || "?")}</code>`;
    } else if (kind === "every") {
      const iv = s.interval_s || 0;
      if (iv >= 3600 && iv % 3600 === 0) metaStr = `🔄 Every ${iv / 3600}h`;
      else if (iv >= 60) metaStr = `🔄 Every ${Math.round(iv / 60)}min`;
      else metaStr = `🔄 Every ${iv}s`;
    } else if (kind === "at") {
      const d = s.run_at ? new Date(s.run_at * 1000) : null;
      metaStr = d ? `📌 ${d.toLocaleString("zh-CN")}` : "📌 --";
    } else {
      const timeStr = s.time || "--:--";
      const repeatStr = repeatLabels[s.repeat] || s.repeat;
      const dateStr = s.date ? ` · ${s.date}` : "";
      metaStr = `${timeStr} · ${repeatStr}${dateStr}`;
    }
    const kindBadge = kind !== "simple" ? ` <span class="badge kind-badge">${kind.toUpperCase()}</span>` : "";
    return `
      <div class="schedule-card${disabledClass}" data-id="${s.id}">
        <div class="schedule-card-top">
          <div class="schedule-card-info">
            <div class="schedule-card-title">${icon} ${escapeHtml(s.title || "Untitled")}</div>
            <div class="schedule-card-meta">
              <span class="badge ${badgeClass}">${badgeLabel}</span>${kindBadge}
              <span>${metaStr}</span>
            </div>
          </div>
          <label class="schedule-toggle">
            <input type="checkbox" ${checked} data-action="toggle" data-id="${s.id}" />
            <span class="slider"></span>
          </label>
        </div>
        <div class="schedule-card-actions">
          <button data-action="edit" data-id="${s.id}">✏️ Edit</button>
          <button data-action="run" data-id="${s.id}" class="run-btn">▶ Run</button>
          <button data-action="delete" data-id="${s.id}" class="delete-btn">🗑 Delete</button>
        </div>
      </div>`;
  }).join("");
  list.querySelectorAll("[data-action]").forEach(el => {
    el?.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = el.dataset.id;
      const action = el.dataset.action;
      if (action === "toggle") handleScheduleToggle(id, el.checked);
      else if (action === "edit") openScheduleModal(id);
      else if (action === "delete") handleScheduleDelete(id);
      else if (action === "run") handleScheduleRun(id);
    });
    if (el.tagName === "INPUT") {
      el?.addEventListener("change", (e) => {
        e.stopPropagation();
        handleScheduleToggle(el.dataset.id, el.checked);
      });
    }
  });
}

// ── Modal ──
function getSelectedType() {
  const active = document.querySelector(".type-btn.active");
  return active ? active.dataset.type : "task";
}

function setSelectedType(type) {
  scheduleEls.typeBtns.forEach(btn => {
    btn.classList.toggle("active", btn.dataset.type === type);
  });
  scheduleEls.promptGroup.style.display = type === "task" ? "" : "none";
}

function getScheduleKind() {
  const active = document.querySelector(".kind-btn.active");
  return active ? active.dataset.kind : "simple";
}

function setScheduleKind(kind) {
  scheduleEls.kindBtns.forEach(btn => {
    btn.classList.toggle("active", btn.dataset.kind === kind);
  });
  scheduleEls.simpleFields.classList.toggle("hidden", kind !== "simple");
  scheduleEls.cronFields.classList.toggle("hidden", kind !== "cron");
  scheduleEls.everyFields.classList.toggle("hidden", kind !== "every");
  scheduleEls.atFields.classList.toggle("hidden", kind !== "at");
}

function openScheduleModal(editId = null) {
  state.editingScheduleId = editId;
  if (editId) {
    const s = state.schedules.find(x => x.id === editId);
    if (!s) return;
    scheduleEls.modalTitle.textContent = "Edit Schedule";
    scheduleEls.titleInput.value = s.title || "";
    scheduleEls.timeInput.value = s.time || "09:00";
    scheduleEls.dateInput.value = s.date || "";
    scheduleEls.repeatSelect.value = s.repeat || "daily";
    scheduleEls.promptInput.value = s.prompt || "";
    setSelectedType(s.type || "task");
    // Populate new fields
    const kind = s.schedule_kind || "simple";
    setScheduleKind(kind);
    if (scheduleEls.cronInput) scheduleEls.cronInput.value = s.cron_expr || "";
    if (kind === "every" && s.interval_s) {
      if (s.interval_s >= 3600 && s.interval_s % 3600 === 0) {
        scheduleEls.everyInput.value = s.interval_s / 3600;
        scheduleEls.everyUnit.value = "3600";
      } else if (s.interval_s >= 60 && s.interval_s % 60 === 0) {
        scheduleEls.everyInput.value = s.interval_s / 60;
        scheduleEls.everyUnit.value = "60";
      } else {
        scheduleEls.everyInput.value = s.interval_s;
        scheduleEls.everyUnit.value = "1";
      }
    }
    if (kind === "at" && s.run_at) {
      const d = new Date(s.run_at * 1000);
      const pad = n => String(n).padStart(2, "0");
      scheduleEls.atInput.value = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
    }
    scheduleEls.deleteBtn.style.display = "";
  } else {
    scheduleEls.modalTitle.textContent = "New Schedule";
    scheduleEls.titleInput.value = "";
    scheduleEls.timeInput.value = "09:00";
    scheduleEls.dateInput.value = "";
    scheduleEls.repeatSelect.value = "daily";
    scheduleEls.promptInput.value = "";
    setSelectedType("task");
    setScheduleKind("simple");
    if (scheduleEls.cronInput) scheduleEls.cronInput.value = "";
    if (scheduleEls.everyInput) scheduleEls.everyInput.value = "30";
    if (scheduleEls.everyUnit) scheduleEls.everyUnit.value = "60";
    if (scheduleEls.atInput) scheduleEls.atInput.value = "";
    scheduleEls.deleteBtn.style.display = "none";
  }
  scheduleEls.modal.classList.remove("hidden");
  scheduleEls.titleInput.focus();
}

function closeScheduleModal() {
  scheduleEls.modal.classList.add("hidden");
  state.editingScheduleId = null;
}

async function handleScheduleSave() {
  const title = scheduleEls.titleInput.value.trim();
  const type = getSelectedType();
  const prompt = scheduleEls.promptInput.value.trim();
  if (!title) { showToast("Please enter a title"); return; }
  if (type === "task" && !prompt) { showToast("Please enter a prompt for the task"); return; }
  const schedule_kind = getScheduleKind();
  // Build body based on kind
  // Auto-detect browser timezone
  const body = { title, type, prompt, schedule_kind };
  try { body.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone; } catch (e) { }
  if (schedule_kind === "simple") {
    body.time = scheduleEls.timeInput.value;
    body.date = scheduleEls.dateInput.value;
    body.repeat = scheduleEls.repeatSelect.value;
    if (!body.time) { showToast("Please select a time"); return; }
  } else if (schedule_kind === "cron") {
    body.cron_expr = (scheduleEls.cronInput?.value || "").trim();
    if (!body.cron_expr) { showToast("Please enter a cron expression"); return; }
  } else if (schedule_kind === "every") {
    const val = parseInt(scheduleEls.everyInput?.value || "0", 10);
    const unit = parseInt(scheduleEls.everyUnit?.value || "60", 10);
    body.interval_s = val * unit;
    if (!body.interval_s || body.interval_s <= 0) { showToast("Please enter a valid interval"); return; }
  } else if (schedule_kind === "at") {
    const dtVal = scheduleEls.atInput?.value;
    if (!dtVal) { showToast("Please select a date and time"); return; }
    body.run_at = Math.floor(new Date(dtVal).getTime() / 1000);
    if (body.run_at <= Math.floor(Date.now() / 1000)) { showToast("Run At must be in the future"); return; }
  }
  try {
    if (state.editingScheduleId) {
      const res = await apiFetch(`/v1/schedules/${encodeURIComponent(state.editingScheduleId)}`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || `HTTP ${res.status}`);
      }
    } else {
      const res = await apiFetch("/v1/schedules", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || `HTTP ${res.status}`);
      }
    }
    await loadSchedules();
    closeScheduleModal();
    showToast(state.editingScheduleId ? "Schedule updated ✓" : "Schedule created ✓");
  } catch (err) {
    console.error("[Schedule] Save failed:", err);
    showToast(err.message || "Failed to save schedule");
  }
}

async function handleScheduleToggle(id, enabled) {
  try {
    const res = await apiFetch(`/v1/schedules/${encodeURIComponent(id)}`, {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    await loadSchedules();
  } catch (err) {
    console.error("[Schedule] Toggle failed:", err);
    showToast("Failed to update schedule");
  }
}

async function handleScheduleDelete(id) {
  try {
    const res = await apiFetch(`/v1/schedules/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    await loadSchedules();
    closeScheduleModal();
    showToast("Schedule deleted");
  } catch (err) {
    console.error("[Schedule] Delete failed:", err);
    showToast("Failed to delete schedule");
  }
}

async function handleScheduleRun(id) {
  try {
    showToast("⏰ Running schedule...");
    const res = await apiFetch(`/v1/schedules/${encodeURIComponent(id)}/run`, { method: "POST" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    showToast(data.type === "task" ? `✅ Task completed` : `🔔 Reminder fired`, 3000);
    await loadSchedules();
  } catch (err) {
    console.error("[Schedule] Run failed:", err);
    showToast("Failed to run schedule");
  }
}

// ── Event Bindings ──
scheduleEls.navBtn?.addEventListener("click", toggleSchedulePanel);
scheduleEls.closeBtn?.addEventListener("click", () => scheduleEls.panel.classList.remove("open"));
scheduleEls.newBtn?.addEventListener("click", () => openScheduleModal());
scheduleEls.closeModal?.addEventListener("click", closeScheduleModal);
scheduleEls.cancelBtn?.addEventListener("click", closeScheduleModal);
scheduleEls.saveBtn?.addEventListener("click", handleScheduleSave);
scheduleEls.deleteBtn?.addEventListener("click", () => {
  if (state.editingScheduleId) handleScheduleDelete(state.editingScheduleId);
});
scheduleEls.typeBtns.forEach(btn => {
  btn?.addEventListener("click", () => setSelectedType(btn.dataset.type));
});
scheduleEls.kindBtns.forEach(btn => {
  btn?.addEventListener("click", () => setScheduleKind(btn.dataset.kind));
});
// Cron preset buttons
document.querySelectorAll(".cron-preset-btn").forEach(btn => {
  btn?.addEventListener("click", () => {
    if (scheduleEls.cronInput) scheduleEls.cronInput.value = btn.dataset.cron;
  });
});
scheduleEls.modal?.addEventListener("click", (e) => {
  if (e.target === scheduleEls.modal) closeScheduleModal();
});

// ── Init (load from server) ──
loadSchedules();

// Server handles schedule execution — no client-side timer needed!


// ════════════════════════════════════════════════════
// ─── Memory Panel Module ──────────────────────────
// ════════════════════════════════════════════════════

const memoryEls = {
  panel: document.querySelector("#memory-panel"),
  closeBtn: document.querySelector("#close-memory-panel"),
  searchInput: document.querySelector("#memory-search-input"),
  searchBtn: document.querySelector("#memory-search-btn"),
  stats: document.querySelector("#memory-stats"),
  list: document.querySelector("#memory-list"),
  createBtn: document.querySelector("#memory-create-btn"),
  importBtn: document.querySelector("#memory-import-btn"),
  importFile: document.querySelector("#memory-import-file"),
  navBtn: document.querySelector("#nav-memory"),
  modal: document.querySelector("#memory-modal"),
  modalTitle: document.querySelector("#memory-modal-title"),
  closeModal: document.querySelector("#close-memory-modal"),
  contentInput: document.querySelector("#memory-content-input"),
  tagsInput: document.querySelector("#memory-tags-input"),
  alwaysOn: document.querySelector("#memory-always-on"),
  saveBtn: document.querySelector("#save-memory-btn"),
  cancelBtn: document.querySelector("#cancel-memory-modal"),
  deleteBtn: document.querySelector("#delete-memory-btn"),
};

state.memories = [];
state.editingMemoryId = null;

function toggleMemoryPanel() {
  const isOpen = memoryEls.panel?.classList.contains("open");
  if (isOpen) {
    memoryEls.panel.classList.remove("open");
  } else {
    // Close other panels
    elements.settingsPanel?.classList.remove("open");
    scheduleEls.panel?.classList.remove("open");
    memoryEls.panel.classList.add("open");
    loadMemories();
    loadMemoryStatus();
  }
}

async function loadMemoryStatus() {
  try {
    const res = await apiFetch("/v1/memories/status");
    if (!res.ok) return;
    const data = await res.json();
    if (memoryEls.stats) {
      const vec = data.vec_available ? "✓ Vector" : "✗ Vector";
      const fts = data.fts_available ? "✓ FTS" : "✗ FTS";
      memoryEls.stats.textContent = `${data.chunk_count || 0} memories · ${data.file_count || 0} files · ${vec} · ${fts}`;
    }
  } catch (e) {
    console.error("[Memory] Status failed", e);
  }
}

async function loadMemories(query = "") {
  try {
    let res;
    if (query.trim()) {
      res = await apiFetch(`/v1/memories/search?q=${encodeURIComponent(query)}&limit=50`);
    } else {
      res = await apiFetch("/v1/memories?limit=100");
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.memories = data.data || [];
    renderMemoryList();
  } catch (e) {
    console.error("[Memory] Load failed", e);
    if (memoryEls.list) {
      memoryEls.list.innerHTML = '<div class="memory-empty">Failed to load memories</div>';
    }
  }
}

function renderMemoryList() {
  if (!memoryEls.list) return;
  if (!state.memories.length) {
    memoryEls.list.innerHTML = '<div class="memory-empty">No memories found</div>';
    return;
  }
  memoryEls.list.innerHTML = state.memories.map(m => {
    const tags = (m.tags || []);
    const tagsHtml = tags.map(t =>
      `<span class="memory-tag">${escapeHtml(t)}</span>`
    ).join("");
    const isAlwaysOn = m.trigger === "always_on";
    const alwaysOnBadge = isAlwaysOn ? '<span class="memory-tag always-on">Always On</span>' : "";
    const timeStr = m.updated_at ? new Date(m.updated_at * 1000).toLocaleDateString("zh-CN") : "";
    return `
      <div class="memory-card" data-id="${escapeHtml(m.id)}">
        <div class="memory-card-content">${escapeHtml(m.content)}</div>
        <div class="memory-card-meta">
          ${alwaysOnBadge}${tagsHtml}
          <span class="memory-card-time">${timeStr}</span>
        </div>
      </div>`;
  }).join("");

  memoryEls.list.querySelectorAll(".memory-card").forEach(card => {
    card?.addEventListener("click", () => {
      const id = card.dataset.id;
      const mem = state.memories.find(m => m.id === id);
      if (mem) openMemoryModal(mem);
    });
  });
}

function openMemoryModal(mem = null) {
  state.editingMemoryId = mem?.id || null;
  if (memoryEls.modalTitle) {
    memoryEls.modalTitle.textContent = mem ? "Edit Memory" : "New Memory";
  }
  if (memoryEls.contentInput) memoryEls.contentInput.value = mem?.content || "";
  if (memoryEls.tagsInput) memoryEls.tagsInput.value = (mem?.tags || []).join(", ");
  if (memoryEls.alwaysOn) memoryEls.alwaysOn.checked = mem?.trigger === "always_on";
  if (memoryEls.deleteBtn) memoryEls.deleteBtn.style.display = mem ? "" : "none";
  memoryEls.modal?.classList.remove("hidden");
  memoryEls.contentInput?.focus();
}

function closeMemoryModal() {
  memoryEls.modal?.classList.add("hidden");
  state.editingMemoryId = null;
}

async function handleMemorySave() {
  const content = memoryEls.contentInput?.value.trim();
  if (!content) { showToast("Content is required"); return; }
  const tagsRaw = memoryEls.tagsInput?.value || "";
  const tags = tagsRaw.split(",").map(t => t.trim()).filter(Boolean);
  const always_on = memoryEls.alwaysOn?.checked || false;

  try {
    if (state.editingMemoryId) {
      // Update existing
      const res = await apiFetch(`/v1/memories/${encodeURIComponent(state.editingMemoryId)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content, tags }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
    } else {
      // Create new
      const res = await apiFetch("/v1/memories", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content, tags, always_on }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
    }
    await loadMemories(memoryEls.searchInput?.value || "");
    await loadMemoryStatus();
    closeMemoryModal();
    showToast(state.editingMemoryId ? "Memory updated ✓" : "Memory created ✓");
  } catch (e) {
    console.error("[Memory] Save failed", e);
    showToast("Failed to save memory");
  }
}

async function handleMemoryDelete() {
  const id = state.editingMemoryId;
  if (!id) return;
  const confirmed = await showConfirm("确定要删除这条记忆吗？");
  if (!confirmed) return;
  try {
    const res = await apiFetch(`/v1/memories/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    await loadMemories(memoryEls.searchInput?.value || "");
    await loadMemoryStatus();
    closeMemoryModal();
    showToast("Memory deleted ✓");
  } catch (e) {
    console.error("[Memory] Delete failed", e);
    showToast("Failed to delete memory");
  }
}

async function handleMemoryImport(file) {
  if (!file) return;
  const formData = new FormData();
  formData.append("file", file);
  try {
    showToast("📥 Importing...");
    const res = await apiFetch("/v1/memories/import", {
      method: "POST",
      body: formData,
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    await loadMemories();
    await loadMemoryStatus();
    showToast(`Imported: ${data.chunks || 0} chunks ✓`);
  } catch (e) {
    console.error("[Memory] Import failed", e);
    showToast("Import failed");
  }
}

// ── Memory Event Bindings ──
memoryEls.navBtn?.addEventListener("click", toggleMemoryPanel);
memoryEls.closeBtn?.addEventListener("click", () => memoryEls.panel?.classList.remove("open"));
memoryEls.createBtn?.addEventListener("click", () => openMemoryModal());
memoryEls.closeModal?.addEventListener("click", closeMemoryModal);
memoryEls.cancelBtn?.addEventListener("click", closeMemoryModal);
memoryEls.saveBtn?.addEventListener("click", handleMemorySave);
memoryEls.deleteBtn?.addEventListener("click", handleMemoryDelete);
memoryEls.modal?.addEventListener("click", (e) => {
  if (e.target === memoryEls.modal) closeMemoryModal();
});
memoryEls.searchBtn?.addEventListener("click", () => {
  loadMemories(memoryEls.searchInput?.value || "");
});
memoryEls.searchInput?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    loadMemories(memoryEls.searchInput?.value || "");
  }
});
memoryEls.importBtn?.addEventListener("click", () => memoryEls.importFile?.click());
memoryEls.importFile?.addEventListener("change", (e) => {
  const file = e.target.files?.[0];
  if (file) handleMemoryImport(file);
  e.target.value = "";
});

// ────────────────────────────────────────────────────────────────────
// ─── Cascade Monitor Panel ────────────────────────────────────────
// ────────────────────────────────────────────────────────────────────

let monitorRefreshTimer = null;

function toggleMonitorPanel() {
  const panel = elements.monitorPanel;
  if (!panel) return;
  const isOpen = panel.classList.toggle("open");
  if (isOpen) {
    refreshMonitorData();
    // Auto-refresh while open
    monitorRefreshTimer = setInterval(refreshMonitorData, 3000);
  } else {
    clearInterval(monitorRefreshTimer);
    monitorRefreshTimer = null;
  }
}

function closeMonitorPanel() {
  elements.monitorPanel?.classList.remove("open");
  clearInterval(monitorRefreshTimer);
  monitorRefreshTimer = null;
}

function formatDuration(ms) {
  if (ms < 1000) return `${ms}ms`;
  const secs = Math.floor(ms / 1000);
  if (secs < 60) return `${secs}s`;
  const mins = Math.floor(secs / 60);
  const remSecs = secs % 60;
  if (mins < 60) return `${mins}m${remSecs}s`;
  const hrs = Math.floor(mins / 60);
  const remMins = mins % 60;
  return `${hrs}h${remMins}m`;
}

function formatTime(ts) {
  const d = new Date(ts);
  return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

async function refreshMonitorData() {
  const list = elements.monitorSessionList;
  if (!list) return;

  try {
    const res = await apiFetch("/v1/cascade/list");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const sessions = await res.json();

    if (!sessions.length) {
      list.innerHTML = `<div class="monitor-empty">No active cascades</div>`;
      return;
    }

    // Sort: running first, then by startedAt desc
    sessions.sort((a, b) => {
      if (a.status === "running" && b.status !== "running") return -1;
      if (b.status === "running" && a.status !== "running") return 1;
      return b.startedAt - a.startedAt;
    });

    const now = Date.now();
    list.innerHTML = sessions.map(s => {
      const duration = formatDuration(s.durationMs || (now - s.startedAt));
      const startTime = formatTime(s.startedAt);
      const question = s.question || "(no prompt)";
      const shortId = s.cascadeId.length > 12 ? s.cascadeId.slice(0, 12) + "…" : s.cascadeId;
      const isRunning = s.status === "running";

      return `
        <div class="monitor-card">
          <div class="monitor-card-top">
            <span class="monitor-status ${s.status}">${s.status}</span>
            <span class="monitor-card-id" title="${s.cascadeId}">${shortId}</span>
          </div>
          <div class="monitor-card-question" title="${question.replace(/"/g, '&quot;')}">${question}</div>
          <div class="monitor-card-meta">
            <span>⏱ ${duration}</span>
            <span>🕐 ${startTime}</span>
            <span>🤖 ${s.model || "?"}</span>
            <span>📦 ${s.chunkCount} chunks</span>
          </div>
          ${isRunning ? `
            <div class="monitor-card-actions">
              <button class="monitor-kill-btn" onclick="killCascade('${s.cascadeId}', this)">⛔ Terminate</button>
            </div>
          ` : ""}
        </div>
      `;
    }).join("");
  } catch (err) {
    console.error("[Monitor] Failed to fetch:", err);
    list.innerHTML = `<div class="monitor-empty">Failed to load: ${err.message}</div>`;
  }
}

async function killCascade(cascadeId, btn) {
  // If already in confirm state, execute the kill
  if (btn.dataset.confirmed === "1") {
    btn.disabled = true;
    btn.textContent = "Terminating…";
    try {
      const res = await apiFetch(`/v1/cascade/${encodeURIComponent(cascadeId)}/cancel`, { method: "POST" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      showToast(`Cascade ${cascadeId.slice(0, 8)}… terminated ✓`);
      setTimeout(refreshMonitorData, 500);
    } catch (err) {
      showToast(`Failed to terminate: ${err.message}`);
      btn.disabled = false;
      btn.textContent = "⛔ Terminate";
      btn.dataset.confirmed = "";
    }
    return;
  }

  // First click: show inline confirm
  btn.dataset.confirmed = "1";
  const actionsDiv = btn.parentElement;
  btn.textContent = "⚠ Sure?";
  btn.classList.add("confirming");

  const cancelBtn = document.createElement("button");
  cancelBtn.className = "monitor-kill-btn cancel";
  cancelBtn.textContent = "Cancel";
  cancelBtn.style.background = "rgba(148, 163, 184, 0.1)";
  cancelBtn.style.color = "var(--muted)";
  cancelBtn.style.borderColor = "rgba(148, 163, 184, 0.2)";
  cancelBtn.style.marginRight = "6px";
  cancelBtn.onclick = () => {
    btn.textContent = "⛔ Terminate";
    btn.dataset.confirmed = "";
    btn.classList.remove("confirming");
    cancelBtn.remove();
  };
  actionsDiv.insertBefore(cancelBtn, btn);

  // Auto-reset after 3s
  setTimeout(() => {
    if (btn.dataset.confirmed === "1" && !btn.disabled) {
      btn.textContent = "⛔ Terminate";
      btn.dataset.confirmed = "";
      btn.classList.remove("confirming");
      cancelBtn.remove();
    }
  }, 3000);
}

// Wire up events (expose killCascade globally for inline onclick in module scope)
window.killCascade = killCascade;
elements.sidebarFooter?.addEventListener("dblclick", (e) => {
  // Don't intercept if they double-clicked the cascade ID text (which copies it)
  if (e.target === elements.cascadeIdText || elements.cascadeIdText?.contains(e.target)) return;
  toggleMonitorPanel();
});
elements.refreshMonitorButton?.addEventListener("click", refreshMonitorData);
elements.closeMonitorButton?.addEventListener("click", closeMonitorPanel);


// ════════════════════════════════════════════════════
// ─── Sidebar Toggle ───

(function initSidebarToggle() {
  const appShell = document.querySelector(".app-shell");
  const toggleBtn = document.getElementById("sidebar-toggle");
  const expandBtn = document.getElementById("sidebar-expand");
  if (!appShell) return;

  function setSidebarCollapsed(collapsed) {
    appShell.classList.toggle("sidebar-collapsed", collapsed);
    try { localStorage.setItem("sidebar_collapsed", collapsed ? "1" : ""); } catch { }
  }

  // Restore saved state
  try {
    if (localStorage.getItem("sidebar_collapsed") === "1") {
      setSidebarCollapsed(true);
    }
  } catch { }

  if (toggleBtn) {
    toggleBtn?.addEventListener("click", () => {
      setSidebarCollapsed(!appShell.classList.contains("sidebar-collapsed"));
    });
  }
  if (expandBtn) {
    expandBtn?.addEventListener("click", () => setSidebarCollapsed(false));
  }

  // Keyboard shortcut: Cmd/Ctrl+B to toggle sidebar
  document?.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "b") {
      e.preventDefault();
      setSidebarCollapsed(!appShell.classList.contains("sidebar-collapsed"));
    }
  });
})();

// ─── Send Button Active State ───

(function initSendButtonState() {
  const input = document.querySelector("#prompt-input");
  const btn = document.querySelector("#send-button");
  if (!input || !btn) return;

  function updateState() {
    btn.classList.toggle("active", input.value.trim().length > 0);
  }

  input?.addEventListener("input", updateState);
  // Also check on focus in case of paste
  input?.addEventListener("focus", updateState);
  // Initial state
  updateState();
})();

// ═══════════════════════════════════════════════════════
// Voice Message — WeChat-style Long-Press Recording
// ═══════════════════════════════════════════════════════

(function initVoiceRecording() {
  const voiceBtn = document.querySelector("#voice-button");
  const overlay = document.querySelector("#voice-recording-overlay");
  const cancelZone = document.querySelector("#voice-cancel-zone");
  const timerEl = document.querySelector("#voice-timer");
  const hintEl = document.querySelector("#voice-hint");
  if (!voiceBtn || !overlay) return;

  let mediaRecorder = null;
  let audioChunks = [];
  let recordingStartTime = 0;
  let timerInterval = null;
  let isRecording = false;
  let isCancelled = false;
  let touchStartY = 0;
  const CANCEL_THRESHOLD = 80; // px upward to cancel

  function formatTime(seconds) {
    const m = Math.floor(seconds / 60);
    const s = Math.floor(seconds % 60);
    return `${m}:${s.toString().padStart(2, "0")}`;
  }

  function updateTimer() {
    if (!timerEl) return;
    const elapsed = (Date.now() - recordingStartTime) / 1000;
    timerEl.textContent = formatTime(elapsed);
  }

  async function startRecording() {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      audioChunks = [];
      isRecording = true;
      isCancelled = false;
      recordingStartTime = Date.now();

      // Prefer webm, fall back to whatever is available
      const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : MediaRecorder.isTypeSupported("audio/webm")
          ? "audio/webm"
          : "";

      mediaRecorder = new MediaRecorder(stream, mimeType ? { mimeType } : {});
      mediaRecorder.ondataavailable = (e) => {
        if (e.data.size > 0) audioChunks.push(e.data);
      };

      mediaRecorder.onstop = () => {
        // Stop all tracks
        stream.getTracks().forEach((t) => t.stop());
      };

      mediaRecorder.start(100); // collect chunks every 100ms

      // Show overlay
      overlay.classList.remove("hidden");
      voiceBtn.classList.add("recording");
      if (timerEl) timerEl.textContent = "0:00";
      if (hintEl) hintEl.textContent = "松开 发送，上滑 取消";
      timerInterval = setInterval(updateTimer, 200);
    } catch (err) {
      console.error("[Voice] Microphone access denied:", err);
      showToast("无法访问麦克风，请检查权限设置");
      isRecording = false;
    }
  }

  function stopRecording() {
    if (!isRecording || !mediaRecorder) return;
    isRecording = false;
    clearInterval(timerInterval);

    const duration = (Date.now() - recordingStartTime) / 1000;
    const wasCancelled = isCancelled;

    overlay.classList.add("hidden");
    voiceBtn.classList.remove("recording");
    cancelZone?.classList.remove("active");

    mediaRecorder.stop();

    if (wasCancelled) {
      showToast("已取消录音");
      return;
    }

    if (duration < 0.5) {
      showToast("录音时间太短");
      return;
    }

    // Process audio after mediaRecorder.onstop resolves
    setTimeout(() => {
      const mimeType = mediaRecorder.mimeType || "audio/webm";
      const blob = new Blob(audioChunks, { type: mimeType });
      const blobUrl = URL.createObjectURL(blob);

      // Convert to base64 and send as voice message
      const reader = new FileReader();
      reader.onloadend = () => {
        const base64DataUri = reader.result; // data:audio/webm;base64,...
        sendVoiceMessage(base64DataUri, blobUrl, duration, mimeType);
      };
      reader.readAsDataURL(blob);
    }, 100);
  }

  function cancelRecording() {
    isCancelled = true;
    stopRecording();
  }

  // ── Interaction: Mouse ──
  voiceBtn?.addEventListener("mousedown", (e) => {
    e.preventDefault();
    touchStartY = e.clientY;
    startRecording();
  });

  document?.addEventListener("mousemove", (e) => {
    if (!isRecording) return;
    const deltaY = touchStartY - e.clientY;
    if (deltaY > CANCEL_THRESHOLD) {
      cancelZone?.classList.add("active");
      if (hintEl) hintEl.textContent = "松开手指，取消发送";
      isCancelled = true;
    } else {
      cancelZone?.classList.remove("active");
      if (hintEl) hintEl.textContent = "松开 发送，上滑 取消";
      isCancelled = false;
    }
  });

  document?.addEventListener("mouseup", () => {
    if (isRecording) stopRecording();
  });

  // ── Interaction: Touch (mobile) ──
  voiceBtn?.addEventListener("touchstart", (e) => {
    e.preventDefault();
    touchStartY = e.touches[0].clientY;
    startRecording();
  }, { passive: false });

  document?.addEventListener("touchmove", (e) => {
    if (!isRecording) return;
    const deltaY = touchStartY - e.touches[0].clientY;
    if (deltaY > CANCEL_THRESHOLD) {
      cancelZone?.classList.add("active");
      if (hintEl) hintEl.textContent = "松开手指，取消发送";
      isCancelled = true;
    } else {
      cancelZone?.classList.remove("active");
      if (hintEl) hintEl.textContent = "松开 发送，上滑 取消";
      isCancelled = false;
    }
  }, { passive: true });

  document?.addEventListener("touchend", () => {
    if (isRecording) stopRecording();
  });

  // ── Send voice message ──
  function sendVoiceMessage(base64DataUri, blobUrl, duration, mimeType) {
    // Create voice bubble in chat
    removeEmptyState();
    const voiceElement = createVoiceBubble(blobUrl, duration);
    const group = document.createElement("div");
    group.className = "exchange-group";

    const messageEl = document.createElement("article");
    messageEl.className = "message user";
    const body = document.createElement("div");
    body.className = "message-body";
    body.appendChild(voiceElement);
    messageEl.appendChild(body);
    group.appendChild(messageEl);
    elements.chatMessages.appendChild(group);
    elements.chatMessages.scrollTop = elements.chatMessages.scrollHeight;

    // Add to state.messages for persistence
    const voiceMsgObj = {
      role: "user",
      content: `🎤 语音消息 (${formatTime(duration)})`,
      element: messageEl,
      attachments: [],
      steps: [],
      stepKeys: new Set(),
      thoughts: [],
      plannerContent: "",
      _isVoice: true,
      _voiceBlobUrl: blobUrl,
      _voiceDuration: duration,
    };
    state.messages.push(voiceMsgObj);
    syncAgentPickerState();

    // Build multipart content with audio part
    const messageContent = [
      { type: "audio", audio: { url: base64DataUri, duration: duration } },
    ];
    // Store multipart audio content on the object so it survives any
    // intermediate serialisation / reference-breaking operations.
    voiceMsgObj._audioContent = messageContent;

    // Create assistant message placeholder
    const assistantMessage = appendMessage("assistant", "");
    saveCurrentChat();

    // Collect active skills
    const activeSkills = state.skills ? state.skills.map((s) => s.name) : [];

    const payload = {
      model: getSelectedModel(),
      agent_id: getSelectedAgentId() || undefined,
      messages: state.messages
        .filter((item) => item.role === "user" || item.role === "assistant")
        .filter((item) => item !== assistantMessage)
        .map((item) => ({
          role: item.role,
          content: buildApiContentForMessage(item),
        })),
      stream: true,
      cascade_id: state.cascadeId,
      skills: activeSkills,
    };

    const abortController = new AbortController();
    state.abortController = abortController;
    setStreamingState(true);

    apiFetch("/v1/chat/completions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: abortController.signal,
    })
      .then(async (response) => {
        if (!response.ok) {
          const text = await response.text();
          throw new Error(text || `HTTP ${response.status}`);
        }
        await readSseStream(response, assistantMessage, state.currentChatId);
      })
      .catch((error) => {
        if (abortController.signal.aborted) {
          assistantMessage.content = assistantMessage.content || "Generation stopped.";
        } else {
          assistantMessage.content = `Request failed: ${error instanceof Error ? error.message : String(error)}`;
        }
        syncAssistantMessage(assistantMessage);
      })
      .finally(() => {
        finalizeAssistantMessage(assistantMessage);
        state.abortController = null;
        setStreamingState(false);
        saveCurrentChat();
      });
  }

  // ── Create voice bubble element (with playback) ──
  function createVoiceBubble(blobUrl, duration) {
    const bubble = document.createElement("div");
    bubble.className = "voice-bubble";

    // Play/pause button
    const playBtn = document.createElement("div");
    playBtn.className = "voice-play-btn";
    playBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="currentColor"><polygon points="5,3 19,12 5,21"></polygon></svg>`;

    // Voice wave lines
    const lines = document.createElement("div");
    lines.className = "voice-lines";
    for (let i = 0; i < 7; i++) {
      lines.appendChild(document.createElement("span"));
    }

    // Duration label
    const dur = document.createElement("span");
    dur.className = "voice-duration";
    dur.textContent = `${Math.ceil(duration)}"`;

    bubble.appendChild(playBtn);
    bubble.appendChild(lines);
    bubble.appendChild(dur);

    // Audio element for playback
    let audio = null;
    let isPlaying = false;

    bubble?.addEventListener("click", () => {
      if (!audio) {
        audio = new Audio(blobUrl);
        audio?.addEventListener("ended", () => {
          isPlaying = false;
          bubble.classList.remove("playing");
          playBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="currentColor"><polygon points="5,3 19,12 5,21"></polygon></svg>`;
        });
      }

      if (isPlaying) {
        audio.pause();
        audio.currentTime = 0;
        isPlaying = false;
        bubble.classList.remove("playing");
        playBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="currentColor"><polygon points="5,3 19,12 5,21"></polygon></svg>`;
      } else {
        audio.play();
        isPlaying = true;
        bubble.classList.add("playing");
        playBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="currentColor"><rect x="5" y="3" width="4" height="18" rx="1"></rect><rect x="15" y="3" width="4" height="18" rx="1"></rect></svg>`;
      }
    });

    return bubble;
  }

  // Helper: Remove empty state if present  
  function removeEmptyState() {
    const empty = elements.chatMessages.querySelector(".empty-state");
    if (empty) empty.remove();
  }

  // Initialize UI state
  fetchDefaultWorkdir();
})();
