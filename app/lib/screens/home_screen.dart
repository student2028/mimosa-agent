import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../widgets/composer_input.dart';
import '../widgets/chat_message.dart';
import '../widgets/empty_state.dart';
import '../states/chat_state.dart';
import '../states/agent_state.dart';
import '../states/arena_state.dart';
import 'settings_screen.dart';
import 'schedule_screen.dart';
import 'agent_profile_screen.dart';
import 'create_arena_screen.dart';
import 'arena_chat_screen.dart';
import '../widgets/agent_picker_sheet.dart';
import '../services/update_service.dart';

class HomeScreen extends StatefulWidget {
  const HomeScreen({super.key});

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen>
    with SingleTickerProviderStateMixin {
  late final TabController _tabController;
  final ScrollController _scrollController = ScrollController();
  bool _userIsScrollingUp = false;
  bool _isProgrammaticScroll = false;
  int _lastMessageCount = 0;
  String? _lastChatId;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 4, vsync: this);
    _scrollController.addListener(_onScroll);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) {
        UpdateService().checkForUpdates(context, silent: true);
      }
    });
  }

  void _onScroll() {
    if (!_scrollController.hasClients) return;
    // Ignore scroll events triggered by our own jumpTo / animateTo
    if (_isProgrammaticScroll) return;
    final pos = _scrollController.position;
    // If user scrolled up more than 80px from bottom, respect their position
    _userIsScrollingUp = pos.maxScrollExtent - pos.pixels > 80;
  }

  void _scrollToBottomIfNeeded() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!_scrollController.hasClients) return;
      if (_userIsScrollingUp) return;
      _isProgrammaticScroll = true;
      _scrollController.jumpTo(_scrollController.position.maxScrollExtent);
      _isProgrammaticScroll = false;
    });
  }

  @override
  void dispose() {
    _scrollController.removeListener(_onScroll);
    _tabController.dispose();
    _scrollController.dispose();
    super.dispose();
  }

  void _switchToChat() {
    _tabController.animateTo(0);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    return Scaffold(
      backgroundColor: colorScheme.surface,
      appBar: AppBar(
        leading: Padding(
          padding: const EdgeInsets.only(left: 12),
          child: Center(
            child: Container(
              width: 32,
              height: 32,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                border: Border.all(
                  color: const Color(0xFF3B82F6).withValues(alpha: 0.3),
                  width: 1.5,
                ),
                image: const DecorationImage(
                  image: AssetImage('assets/ai-avatar.png'),
                  fit: BoxFit.cover,
                ),
              ),
            ),
          ),
        ),
        centerTitle: true,
        title: Consumer2<ChatState, AgentState>(
          builder: (context, chatState, agentState, _) {
            final chat = chatState.currentChat;
            final titleStr = chat?.title ?? 'Mimosa';

            final agentId = chat?.agentId;
            String? agentName;
            if (agentId != null && agentId.isNotEmpty) {
              final profile = agentState.profiles
                  .where((p) => p.agentId == agentId)
                  .firstOrNull;
              if (profile != null) {
                agentName = profile.name;
              }
            }

            Widget titleContent;
            if (agentName != null) {
              titleContent = Column(
                crossAxisAlignment: CrossAxisAlignment.center,
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(
                    titleStr,
                    style: const TextStyle(
                      fontSize: 16,
                      fontWeight: FontWeight.w600,
                    ),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                  ),
                  Text(
                    'Agent: $agentName',
                    style: TextStyle(
                      fontSize: 11,
                      color: colorScheme.secondary,
                      fontWeight: FontWeight.w400,
                    ),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                  ),
                ],
              );
            } else {
              titleContent = Text(titleStr, maxLines: 1, overflow: TextOverflow.ellipsis);
            }

            return GestureDetector(
              onTap: () {
                showModalBottomSheet(
                  context: context,
                  isScrollControlled: true,
                  backgroundColor: Colors.transparent,
                  builder: (_) => AgentPickerSheet(
                    onChatCreated: (agentId, allowedTools) async {
                      await chatState.createNewChat(
                        agentId: agentId,
                        allowedTools: allowedTools,
                      );
                      _switchToChat();
                    },
                  ),
                );
              },
              behavior: HitTestBehavior.opaque,
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                decoration: BoxDecoration(
                  color: Colors.transparent,
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Flexible(child: titleContent),
                    const SizedBox(width: 8),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                      decoration: BoxDecoration(
                        color: colorScheme.primary.withValues(alpha: 0.1),
                        borderRadius: BorderRadius.circular(12),
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Icon(Icons.add, size: 14, color: colorScheme.primary),
                          const SizedBox(width: 2),
                          Text(
                            '新对话',
                            style: TextStyle(
                              fontSize: 11,
                              fontWeight: FontWeight.w600,
                              color: colorScheme.primary,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
              ),
            );
          },
        ),
        actions: [
          IconButton(
            icon: const Icon(Icons.settings_outlined, size: 22),
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(builder: (_) => const SettingsScreen()),
            ),
          ),
          const SizedBox(width: 4),
        ],
        bottom: TabBar(
          controller: _tabController,
          tabs: const [
            Tab(text: '对话'),
            Tab(text: '列表'),
            Tab(text: '智能体'),
            Tab(text: '日程'),
          ],
        ),
      ),
      body: TabBarView(
        controller: _tabController,
        children: [
          _buildChatTab(context),
          _ChatListTab(onSwitchToChat: _switchToChat),
          const _AgentsTab(),
          const ScheduleScreen(embedded: true),
        ],
      ),
    );
  }

  Widget _buildChatTab(BuildContext context) {
    final colorScheme = Theme.of(context).colorScheme;
    return Column(
      children: [
        Expanded(
          child: Consumer<ChatState>(
            builder: (context, chatState, child) {
              final messages = chatState.currentMessages;
              final currentChatId = chatState.currentChatId;

              // Reset scroll lock when chat switches or message count changes
              // (user sent new message, retry removed messages, etc.)
              if (currentChatId != _lastChatId) {
                _lastChatId = currentChatId;
                _userIsScrollingUp = false;
                _lastMessageCount = messages.length;
              } else if (messages.length != _lastMessageCount) {
                _userIsScrollingUp = false;
                _lastMessageCount = messages.length;
              }

              if (messages.isEmpty) {
                return const EmptyState();
              }
              _scrollToBottomIfNeeded();
              return Stack(
                clipBehavior: Clip.none,
                children: [
                  ListView.builder(
                    controller: _scrollController,
                    keyboardDismissBehavior:
                        ScrollViewKeyboardDismissBehavior.onDrag,
                    padding: const EdgeInsets.symmetric(
                      horizontal: 16,
                      vertical: 12,
                    ),
                    itemCount: messages.length,
                    itemBuilder: (context, index) {
                      final msg = messages[index];
                      final isLast = index == messages.length - 1;
                      return ChatMessage(
                        text: msg.content,
                        isUser: msg.role == 'user',
                        thoughts: msg.thoughts,
                        steps: msg.steps,
                        attachments: msg.attachments,
                        isVoice: msg.isVoice,
                        voiceDurationSecs: msg.voiceDurationSecs,
                        audioFilePath: msg.audioFilePath,
                        isStreaming:
                            isLast &&
                            chatState.isCurrentChatStreaming &&
                            msg.role == 'assistant',
                        pendingQuestion: msg.pendingQuestion,
                        pendingOptions: msg.pendingOptions,
                        timestamp: msg.timestamp,
                        cascadeId: msg.role == 'assistant'
                            ? chatState.currentChat?.cascadeId
                            : null,
                        onCancelStep:
                            msg.role == 'assistant' &&
                                chatState.currentChat?.cascadeId != null
                            ? chatState.cancelCascadeStep
                            : null,
                        onOptionSelected: (msg.pendingQuestion != null)
                            ? (answer) => chatState.answerQuestion(answer)
                            : null,
                        onRetry:
                            (!chatState.isCurrentChatStreaming &&
                                msg.role == 'assistant' &&
                                isLast &&
                                msg.content.isNotEmpty)
                            ? () {
                                final userMsgs = messages
                                    .where((m) => m.role == 'user')
                                    .toList();
                                if (userMsgs.isNotEmpty) {
                                  final lastUser = userMsgs.last;
                                  chatState.currentChat!.messages.removeLast();
                                  chatState.currentChat!.messages.removeLast();
                                  if (lastUser.isVoice && lastUser.audioFilePath != null) {
                                    chatState.sendVoiceMessage(
                                      audioFilePath: lastUser.audioFilePath!,
                                      durationSecs: lastUser.voiceDurationSecs,
                                    );
                                  } else {
                                    chatState.sendMessage(
                                      lastUser.content,
                                      attachments: lastUser.attachments,
                                    );
                                  }
                                }
                              }
                            : null,
                      );
                    },
                  ),
                  // Floating "New Chat" button over the messages
                  Positioned(
                    bottom: -8,
                    left: 0,
                    right: 0,
                    child: Center(
                      child: GestureDetector(
                        onTap: () {
                          showModalBottomSheet(
                            context: context,
                            isScrollControlled: true,
                            backgroundColor: Colors.transparent,
                            builder: (_) => AgentPickerSheet(
                              onChatCreated: (agentId, allowedTools) async {
                                await chatState.createNewChat(
                                  agentId: agentId,
                                  allowedTools: allowedTools,
                                );
                                _switchToChat();
                              },
                            ),
                          );
                        },
                        child: Container(
                          padding: const EdgeInsets.symmetric(
                            horizontal: 14,
                            vertical: 8,
                          ),
                          decoration: BoxDecoration(
                            color: colorScheme.surface.withValues(alpha: 0.6),
                            borderRadius: BorderRadius.circular(20),
                          ),
                          child: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(
                                Icons.auto_awesome_rounded,
                                size: 16,
                                color: colorScheme.primary,
                              ),
                              const SizedBox(width: 5),
                              Text(
                                '新对话',
                                style: TextStyle(
                                  fontSize: 13,
                                  fontWeight: FontWeight.w600,
                                  color: colorScheme.primary,
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
              );
            },
          ),
        ),

        const ComposerInput(),
      ],
    );
  }
}

// ─── Chat list tab ───
class _ChatListTab extends StatelessWidget {
  final VoidCallback onSwitchToChat;
  const _ChatListTab({required this.onSwitchToChat});

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    return Consumer2<ChatState, AgentState>(
      builder: (context, chatState, agentState, _) {
        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            // Section Header & New Chat Button
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 24, 20, 8),
              child: Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text(
                    '历史对话',
                    style: TextStyle(
                      fontSize: 13,
                      color: const Color(0xFF8F959E),
                      fontWeight: FontWeight.w400,
                    ),
                  ),
                  OutlinedButton(
                    onPressed: () {
                      showModalBottomSheet(
                        context: context,
                        isScrollControlled: true,
                        backgroundColor: Colors.transparent,
                        builder: (_) => AgentPickerSheet(
                          onChatCreated: (agentId, allowedTools) async {
                            await chatState.createNewChat(
                              agentId: agentId,
                              allowedTools: allowedTools,
                            );
                            onSwitchToChat();
                          },
                        ),
                      );
                    },
                    style: OutlinedButton.styleFrom(
                      foregroundColor: const Color(0xFF1F2329),
                      side: const BorderSide(
                        color: Color(0xFFE8E9EB),
                        width: 0.5,
                      ),
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(20),
                      ),
                      padding: const EdgeInsets.symmetric(
                        horizontal: 14,
                        vertical: 0,
                      ),
                      minimumSize: const Size(0, 32),
                      elevation: 0,
                      backgroundColor: Colors.white,
                    ),
                    child: const Text(
                      '＋ 新对话',
                      style: TextStyle(
                        fontSize: 13,
                        fontWeight: FontWeight.w400,
                      ),
                    ),
                  ),
                ],
              ),
            ),

            // Chat list
            Expanded(
              child: chatState.chatHistory.isEmpty
                  ? Center(
                      child: Column(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          Icon(
                            Icons.chat_bubble_outline_rounded,
                            size: 48,
                            color: Colors.grey[300],
                          ),
                          const SizedBox(height: 12),
                          Text(
                            '暂无对话记录',
                            style: TextStyle(
                              color: colorScheme.secondary,
                              fontSize: 14,
                            ),
                          ),
                          const SizedBox(height: 4),
                          Text(
                            '点击上方按钮开始新对话',
                            style: TextStyle(
                              color: colorScheme.secondary.withValues(
                                alpha: 0.6,
                              ),
                              fontSize: 12,
                            ),
                          ),
                        ],
                      ),
                    )
                  : ListView.separated(
                      padding: const EdgeInsets.symmetric(vertical: 4),
                      itemCount: chatState.chatHistory.length,
                      separatorBuilder: (context, index) => const Divider(
                        color: Color(0xFFF4F5F6),
                        height: 1,
                        thickness: 0.5,
                      ),
                      itemBuilder: (context, index) {
                        final chat = chatState.chatHistory[index];
                        final isActive = chatState.currentChatId == chat.id;

                        // Minimalist text row
                        return InkWell(
                          onTap: () {
                            chatState.switchToChat(chat.id);
                            onSwitchToChat();
                          },
                          child: Padding(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 20,
                              vertical: 16,
                            ),
                            child: Row(
                              children: [
                                Expanded(
                                  child: Column(
                                    crossAxisAlignment:
                                        CrossAxisAlignment.start,
                                    children: [
                                      Row(
                                        children: [
                                          Expanded(
                                            child: Text(
                                              chat.title,
                                              style: TextStyle(
                                                color: isActive
                                                    ? colorScheme.primary
                                                    : const Color(0xFF1F2329),
                                                fontSize: 14,
                                                fontWeight: isActive
                                                    ? FontWeight.w500
                                                    : FontWeight.w400,
                                                height: 1.2,
                                              ),
                                              maxLines: 1,
                                              overflow: TextOverflow.ellipsis,
                                            ),
                                          ),
                                          if (chatState.sessionStates[chat
                                                          .cascadeId ??
                                                      chat.id] ==
                                                  'running' ||
                                              chatState.sessionStates[chat
                                                          .cascadeId ??
                                                      chat.id] ==
                                                  'busy')
                                            Container(
                                              width: 12,
                                              height: 12,
                                              margin: const EdgeInsets.only(
                                                left: 8,
                                              ),
                                              child: CircularProgressIndicator(
                                                strokeWidth: 2,
                                                color: colorScheme.primary,
                                              ),
                                            ),
                                        ],
                                      ),
                                      if (chat.agentId != null &&
                                          chat.agentId!.isNotEmpty) ...[
                                        const SizedBox(height: 4),
                                        Text(
                                          'Agent: ${agentState.profiles.where((p) => p.agentId == chat.agentId).firstOrNull?.name ?? 'Unknown'}',
                                          style: TextStyle(
                                            color: colorScheme.secondary,
                                            fontSize: 11,
                                          ),
                                          maxLines: 1,
                                          overflow: TextOverflow.ellipsis,
                                        ),
                                      ],
                                    ],
                                  ),
                                ),
                                if (isActive)
                                  Container(
                                    width: 5,
                                    height: 5,
                                    margin: const EdgeInsets.only(left: 10),
                                    decoration: const BoxDecoration(
                                      color: Color(0xFF00B0B9),
                                      shape: BoxShape.circle,
                                    ),
                                  ),
                                GestureDetector(
                                  onTap: () => chatState.deleteChat(chat.id),
                                  behavior: HitTestBehavior.opaque,
                                  child: const Padding(
                                    padding: EdgeInsets.only(
                                      left: 16,
                                      right: 8,
                                      top: 12,
                                      bottom: 12,
                                    ),
                                    child: Icon(
                                      Icons.delete_outline_rounded,
                                      size: 18,
                                      color: Color(0xFFDEE0E3),
                                    ),
                                  ),
                                ),
                              ],
                            ),
                          ),
                        );
                      },
                    ),
            ),
          ],
        );
      },
    );
  }
}

// ─── Agents tab ───
class _AgentsTab extends StatelessWidget {
  const _AgentsTab();

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    return Consumer2<AgentState, ArenaState>(
      builder: (context, agentState, arenaState, _) {
        return RefreshIndicator(
          onRefresh: () async {
            await Future.wait([
              agentState.loadProfiles(),
              arenaState.loadArenas(),
            ]);
          },
          child: ListView(
            padding: const EdgeInsets.all(16),
            children: [
              // Action cards
              Row(
                children: [
                  Expanded(
                    child: _buildActionCard(
                      context,
                      colorScheme,
                      icon: '🌺',
                      title: '新建 Agent',
                      subtitle: '创建自定义角色',
                      onTap: () => Navigator.push(
                        context,
                        MaterialPageRoute(
                          builder: (_) => const AgentProfileScreen(),
                        ),
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: _buildActionCard(
                      context,
                      colorScheme,
                      icon: '💬',
                      title: '新建群聊',
                      subtitle: '多 Agent 协作',
                      onTap: () => Navigator.push(
                        context,
                        MaterialPageRoute(
                          builder: (_) => const CreateArenaScreen(),
                        ),
                      ),
                    ),
                  ),
                ],
              ),

              const SizedBox(height: 24),

              // Agent list section
              _buildSectionTitle(colorScheme, '我的 Agents'),
              const SizedBox(height: 8),

              if (agentState.isLoading)
                const Padding(
                  padding: EdgeInsets.all(24),
                  child: Center(child: CircularProgressIndicator()),
                )
              else if (agentState.profiles.isEmpty)
                _buildEmptyHint(colorScheme, '暂无 Agent，点击上方按钮创建')
              else
                ...agentState.profiles.map(
                  (agent) => Padding(
                    padding: const EdgeInsets.only(bottom: 8),
                    child: InkWell(
                      borderRadius: BorderRadius.circular(14),
                      onTap: () => Navigator.push(
                        context,
                        MaterialPageRoute(
                          builder: (_) => AgentProfileScreen(existing: agent),
                        ),
                      ),
                      child: Container(
                        padding: const EdgeInsets.all(14),
                        decoration: BoxDecoration(
                          color: colorScheme.surface,
                          borderRadius: BorderRadius.circular(14),
                          border: Border.all(
                            color: const Color(0xFFE8E9EB),
                            width: 0.5,
                          ),
                        ),
                        child: Row(
                          children: [
                            Container(
                              width: 40,
                              height: 40,
                              decoration: BoxDecoration(
                                color: const Color(0xFFF5F6F7),
                                borderRadius: BorderRadius.circular(10),
                              ),
                              child: Center(
                                child: Text(
                                  agent.avatar,
                                  style: const TextStyle(fontSize: 22),
                                ),
                              ),
                            ),
                            const SizedBox(width: 12),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    agent.name,
                                    style: TextStyle(
                                      color: colorScheme.onSurface,
                                      fontWeight: FontWeight.w600,
                                      fontSize: 14,
                                    ),
                                  ),
                                  if (agent.model.isNotEmpty)
                                    Text(
                                      agent.model.split('/').last,
                                      style: TextStyle(
                                        color: colorScheme.secondary,
                                        fontSize: 12,
                                      ),
                                    ),
                                ],
                              ),
                            ),
                            if (agent.tags.isNotEmpty)
                              ...agent.tags
                                  .take(2)
                                  .map(
                                    (tag) => Container(
                                      margin: const EdgeInsets.only(left: 4),
                                      padding: const EdgeInsets.symmetric(
                                        horizontal: 8,
                                        vertical: 2,
                                      ),
                                      decoration: BoxDecoration(
                                        color: colorScheme.primary.withValues(
                                          alpha: 0.06,
                                        ),
                                        borderRadius: BorderRadius.circular(8),
                                      ),
                                      child: Text(
                                        tag,
                                        style: TextStyle(
                                          fontSize: 11,
                                          color: colorScheme.primary,
                                        ),
                                      ),
                                    ),
                                  ),
                            const SizedBox(width: 4),
                            Icon(
                              Icons.chevron_right,
                              size: 18,
                              color: colorScheme.secondary,
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
                ),

              const SizedBox(height: 24),

              // Arena list section
              _buildSectionTitle(colorScheme, '群聊会话'),
              const SizedBox(height: 8),

              if (arenaState.arenas.isEmpty)
                _buildEmptyHint(colorScheme, '暂无群聊，点击上方按钮创建')
              else
                ...arenaState.arenas.map(
                  (arena) => Padding(
                    padding: const EdgeInsets.only(bottom: 8),
                    child: InkWell(
                      borderRadius: BorderRadius.circular(14),
                      onTap: () {
                        arenaState.openArena(arena.id);
                        Navigator.push(
                          context,
                          MaterialPageRoute(
                            builder: (_) => const ArenaChatScreen(),
                          ),
                        );
                      },
                      child: Container(
                        padding: const EdgeInsets.all(14),
                        decoration: BoxDecoration(
                          color: colorScheme.surface,
                          borderRadius: BorderRadius.circular(14),
                          border: Border.all(
                            color: const Color(0xFFE8E9EB),
                            width: 0.5,
                          ),
                        ),
                        child: Row(
                          children: [
                            Container(
                              width: 40,
                              height: 40,
                              decoration: BoxDecoration(
                                color: const Color(0xFFF5F6F7),
                                borderRadius: BorderRadius.circular(10),
                              ),
                              child: const Center(
                                child: Text(
                                  '💬',
                                  style: TextStyle(fontSize: 22),
                                ),
                              ),
                            ),
                            const SizedBox(width: 12),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    arena.title,
                                    style: TextStyle(
                                      color: colorScheme.onSurface,
                                      fontWeight: FontWeight.w600,
                                      fontSize: 14,
                                    ),
                                  ),
                                  Row(
                                    children: [
                                      if (arena.participants.isNotEmpty)
                                        Text(
                                          '${arena.participants.length} 位参与者',
                                          style: TextStyle(
                                            color: colorScheme.secondary,
                                            fontSize: 12,
                                          ),
                                        ),
                                      const SizedBox(width: 8),
                                      Container(
                                        padding: const EdgeInsets.symmetric(
                                          horizontal: 6,
                                          vertical: 1,
                                        ),
                                        decoration: BoxDecoration(
                                          color: arena.status == 'concluded'
                                              ? Colors.grey.withValues(
                                                  alpha: 0.1,
                                                )
                                              : const Color(
                                                  0xFF34D399,
                                                ).withValues(alpha: 0.1),
                                          borderRadius: BorderRadius.circular(
                                            4,
                                          ),
                                        ),
                                        child: Text(
                                          arena.status == 'concluded'
                                              ? '已结束'
                                              : '活跃',
                                          style: TextStyle(
                                            fontSize: 11,
                                            color: arena.status == 'concluded'
                                                ? Colors.grey
                                                : const Color(0xFF34D399),
                                          ),
                                        ),
                                      ),
                                    ],
                                  ),
                                ],
                              ),
                            ),
                            Icon(
                              Icons.chevron_right,
                              size: 18,
                              color: colorScheme.secondary,
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
                ),
            ],
          ),
        );
      },
    );
  }

  Widget _buildActionCard(
    BuildContext context,
    ColorScheme colorScheme, {
    required String icon,
    required String title,
    required String subtitle,
    required VoidCallback onTap,
  }) {
    return GestureDetector(
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          gradient: LinearGradient(
            begin: Alignment.topLeft,
            end: Alignment.bottomRight,
            colors: [
              colorScheme.primary.withValues(alpha: 0.05),
              colorScheme.primary.withValues(alpha: 0.01),
            ],
          ),
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: colorScheme.primary.withValues(alpha: 0.1)),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Container(
              padding: const EdgeInsets.all(8),
              decoration: BoxDecoration(
                color: Theme.of(context).brightness == Brightness.light
                    ? Colors.white
                    : colorScheme.surfaceContainerHighest,
                shape: BoxShape.circle,
                boxShadow: [
                  BoxShadow(
                    color: Colors.black.withValues(alpha: 0.05),
                    blurRadius: 4,
                    offset: const Offset(0, 2),
                  ),
                ],
              ),
              child: Text(icon, style: const TextStyle(fontSize: 20)),
            ),
            const SizedBox(height: 10),
            Text(
              title,
              style: TextStyle(
                fontSize: 14,
                fontWeight: FontWeight.w600,
                color: colorScheme.onSurface,
              ),
            ),
            const SizedBox(height: 2),
            Text(
              subtitle,
              style: TextStyle(fontSize: 11, color: colorScheme.secondary),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildSectionTitle(ColorScheme colorScheme, String title) {
    return Row(
      children: [
        Text(
          title,
          style: TextStyle(
            fontSize: 13,
            color: const Color(0xFF8F959E),
            fontWeight: FontWeight.w400,
          ),
        ),
      ],
    );
  }

  Widget _buildEmptyHint(ColorScheme colorScheme, String text) {
    return Container(
      padding: const EdgeInsets.all(24),
      alignment: Alignment.center,
      child: Column(
        children: [
          Icon(Icons.inbox_rounded, size: 36, color: Colors.grey[300]),
          const SizedBox(height: 8),
          Text(
            text,
            style: TextStyle(color: colorScheme.secondary, fontSize: 13),
          ),
        ],
      ),
    );
  }
}
