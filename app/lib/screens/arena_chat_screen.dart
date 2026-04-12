import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:flutter_markdown/flutter_markdown.dart';
import '../states/arena_state.dart';
import '../models/arena_model.dart';
import 'package:flutter/services.dart';

/// Live group chat view for an Arena session.
class ArenaChatScreen extends StatefulWidget {
  const ArenaChatScreen({super.key});

  @override
  State<ArenaChatScreen> createState() => _ArenaChatScreenState();
}

class _ArenaChatScreenState extends State<ArenaChatScreen> {
  final _inputController = TextEditingController();
  final _scrollController = ScrollController();
  double _autoTurns = 56;
  int _lastMessageCount = 0;
  bool _userIsScrollingUp = false;
  bool _isProgrammaticScroll = false;
  bool _showScrollButtons = false;

  @override
  void initState() {
    super.initState();
    _scrollController.addListener(_onScroll);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final arena = context.read<ArenaState>().currentArena;
      if (arena != null) {
        final saved = arena.metadata['default_turns'];
        if (saved is num && saved > 0) {
          setState(() => _autoTurns = saved.toDouble().clamp(0, 1024));
        }
        _lastMessageCount = arena.messages.length;
      }
    });
  }

  @override
  void dispose() {
    _scrollController.removeListener(_onScroll);
    _inputController.dispose();
    _scrollController.dispose();
    super.dispose();
  }

  void _onScroll() {
    if (!_scrollController.hasClients) return;
    if (_isProgrammaticScroll) return;
    final pos = _scrollController.position;

    // Check if we show scroll buttons (only if scrollable content is large enough and we are not at the very bottom/top)
    final shouldShowButtons = pos.maxScrollExtent > 200;
    if (shouldShowButtons != _showScrollButtons) {
      setState(() {
        _showScrollButtons = shouldShowButtons;
      });
    }

    // If user scrolled up more than 80px from bottom, respect their position
    _userIsScrollingUp = pos.maxScrollExtent - pos.pixels > 80;
  }

  void _scrollToBottom() {
    if (_userIsScrollingUp)
      return; // Don't auto-scroll if user is reading history
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!_scrollController.hasClients) return;
      _isProgrammaticScroll = true;
      _scrollController.jumpTo(_scrollController.position.maxScrollExtent);
      _isProgrammaticScroll = false;
    });
  }

  void _forceScrollToBottom() {
    if (!_scrollController.hasClients) return;
    _userIsScrollingUp = false;
    _scrollController.animateTo(
      _scrollController.position.maxScrollExtent,
      duration: const Duration(milliseconds: 300),
      curve: Curves.easeOut,
    );
  }

  void _forceScrollToTop() {
    if (!_scrollController.hasClients) return;
    _userIsScrollingUp = true;
    _scrollController.animateTo(
      0,
      duration: const Duration(milliseconds: 300),
      curve: Curves.easeOut,
    );
  }

  void _sendMessage() {
    final text = _inputController.text.trim();
    if (text.isEmpty) return;
    _inputController.clear();
    FocusScope.of(context).unfocus();
    _userIsScrollingUp = false; // Reset: user sending = wants to see response
    context.read<ArenaState>().sendMessage(text, autoTurns: _autoTurns.round());
    _scrollToBottom();
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    return Consumer<ArenaState>(
      builder: (context, arenaState, _) {
        final arena = arenaState.currentArena;
        if (arena == null) {
          return Scaffold(
            appBar: AppBar(title: const Text('群聊')),
            body: const Center(child: Text('未找到群聊会话')),
          );
        }

        // Only auto-scroll when NEW messages appear
        final newCount = arena.messages.length;
        if (newCount > _lastMessageCount) {
          _lastMessageCount = newCount;
          _scrollToBottom();
        }

        final isConcluded = arena.status == 'concluded';

        return Scaffold(
          appBar: AppBar(
            title: Column(
              children: [
                Text(
                  arena.title,
                  style: const TextStyle(
                    fontSize: 17,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Container(
                      width: 6,
                      height: 6,
                      margin: const EdgeInsets.only(right: 4),
                      decoration: BoxDecoration(
                        shape: BoxShape.circle,
                        color: isConcluded
                            ? Colors.grey
                            : const Color(0xFF34D399),
                      ),
                    ),
                    Text(
                      isConcluded
                          ? '已结束'
                          : (arenaState.isOrchestrating ? '讨论中...' : '活跃'),
                      style: TextStyle(
                        fontSize: 11,
                        color: colorScheme.secondary,
                        fontWeight: FontWeight.w400,
                      ),
                    ),
                    Text(
                      ' · ${arena.participants.length}人',
                      style: TextStyle(
                        fontSize: 11,
                        color: colorScheme.secondary,
                      ),
                    ),
                  ],
                ),
              ],
            ),
            actions: [
              IconButton(
                icon: Icon(
                  Icons.group_outlined,
                  color: colorScheme.secondary,
                  size: 22,
                ),
                onPressed: () => _showParticipants(context, arena, colorScheme),
              ),
            ],
          ),
          body: Column(
            children: [
              // Messages list
              Expanded(
                child: Stack(
                  children: [
                    arena.messages.isEmpty
                        ? _buildEmptyChat(colorScheme, arena)
                        : ListView.builder(
                            controller: _scrollController,
                            keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
                            padding: const EdgeInsets.symmetric(
                              horizontal: 16,
                              vertical: 12,
                            ),
                            itemCount: arena.messages.length,
                            itemBuilder: (context, index) {
                              final msg = arena.messages[index];
                              return _buildMessageBubble(msg, colorScheme);
                            },
                          ),
                    // Quick navigation floating buttons
                    if (_showScrollButtons)
                      Positioned(
                        right: 16,
                        bottom: 16,
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            FloatingActionButton.small(
                              heroTag: 'scrollTop',
                              backgroundColor: colorScheme.surface.withValues(
                                alpha: 0.9,
                              ),
                              elevation: 2,
                              onPressed: _forceScrollToTop,
                              child: Icon(
                                Icons.keyboard_arrow_up_rounded,
                                color: colorScheme.primary,
                              ),
                            ),
                            const SizedBox(height: 8),
                            FloatingActionButton.small(
                              heroTag: 'scrollBottom',
                              backgroundColor: colorScheme.surface.withValues(
                                alpha: 0.9,
                              ),
                              elevation: 2,
                              onPressed: _forceScrollToBottom,
                              child: Icon(
                                Icons.keyboard_arrow_down_rounded,
                                color: colorScheme.primary,
                              ),
                            ),
                          ],
                        ),
                      ),
                  ],
                ),
              ),

              // Orchestrating indicator
              if (arenaState.isOrchestrating)
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 16,
                    vertical: 8,
                  ),
                  child: Row(
                    children: [
                      SizedBox(
                        width: 14,
                        height: 14,
                        child: CircularProgressIndicator(
                          strokeWidth: 2,
                          color: colorScheme.primary,
                        ),
                      ),
                      const SizedBox(width: 8),
                      Text(
                        'Agents 正在讨论中...',
                        style: TextStyle(
                          color: colorScheme.secondary,
                          fontSize: 13,
                        ),
                      ),
                    ],
                  ),
                ),

              // Composer
              if (!isConcluded) _buildComposer(colorScheme, arenaState),
            ],
          ),
        );
      },
    );
  }

  Widget _buildEmptyChat(ColorScheme colorScheme, ArenaSession arena) {
    return Center(
      child: Column(
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          Container(
            width: 64,
            height: 64,
            decoration: BoxDecoration(
              color: colorScheme.primary.withValues(alpha: 0.08),
              shape: BoxShape.circle,
            ),
            child: const Center(
              child: Text('💬', style: TextStyle(fontSize: 32)),
            ),
          ),
          const SizedBox(height: 16),
          Text(
            arena.title,
            style: TextStyle(
              fontSize: 18,
              fontWeight: FontWeight.w600,
              color: colorScheme.onSurface,
            ),
          ),
          const SizedBox(height: 6),
          if (arena.goal.isNotEmpty)
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 40),
              child: Text(
                arena.goal,
                style: TextStyle(fontSize: 14, color: colorScheme.secondary),
                textAlign: TextAlign.center,
              ),
            ),
          const SizedBox(height: 8),
          Text(
            '${arena.participants.length} 位参与者',
            style: TextStyle(fontSize: 13, color: colorScheme.secondary),
          ),
          const SizedBox(height: 20),
          Text(
            '发送消息开始讨论',
            style: TextStyle(
              fontSize: 13,
              color: colorScheme.secondary.withValues(alpha: 0.6),
            ),
          ),
        ],
      ),
    );
  }

  /// Message bubble — matches original chat style: no avatars.
  /// User messages: right-aligned dark bubble.
  /// Agent messages: left-aligned, speaker name as subtle label, then markdown text.
  Widget _buildMessageBubble(ArenaMessage msg, ColorScheme colorScheme) {
    final isUser = msg.kind == 'user';

    if (isUser) {
      return Padding(
        padding: const EdgeInsets.only(bottom: 12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.end,
          children: [
            Container(
              constraints: BoxConstraints(
                maxWidth: MediaQuery.of(context).size.width * 0.75,
              ),
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
              decoration: BoxDecoration(
                color: colorScheme.onSurface,
                borderRadius: const BorderRadius.only(
                  topLeft: Radius.circular(16),
                  topRight: Radius.circular(4),
                  bottomLeft: Radius.circular(16),
                  bottomRight: Radius.circular(16),
                ),
              ),
              child: Text(
                msg.content,
                style: const TextStyle(
                  color: Colors.white,
                  fontSize: 15,
                  height: 1.5,
                ),
              ),
            ),
          ],
        ),
      );
    }

    // Agent message: left-aligned with speaker name and markdown text
    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Padding(
            padding: const EdgeInsets.only(bottom: 4),
            child: Text(
              msg.speakerName,
              style: TextStyle(
                fontSize: 12,
                fontWeight: FontWeight.w600,
                color: colorScheme.primary.withValues(alpha: 0.7),
              ),
            ),
          ),
          MarkdownBody(
            data: msg.content,
            selectable: true,
            softLineBreak: true,
            styleSheet: MarkdownStyleSheet(
              p: TextStyle(
                color: colorScheme.onSurface,
                fontSize: 15,
                height: 1.6,
              ),
              h1: TextStyle(
                color: colorScheme.onSurface,
                fontSize: 20,
                fontWeight: FontWeight.bold,
              ),
              h2: TextStyle(
                color: colorScheme.onSurface,
                fontSize: 18,
                fontWeight: FontWeight.bold,
              ),
              h3: TextStyle(
                color: colorScheme.onSurface,
                fontSize: 16,
                fontWeight: FontWeight.bold,
              ),
              listBullet: TextStyle(
                color: colorScheme.onSurface,
                fontSize: 15,
                height: 1.6,
              ),
              code: const TextStyle(
                backgroundColor: Color(0xFFF0F1F5),
                color: Color(0xFFD63384),
                fontFamily: 'monospace',
                fontSize: 13,
              ),
              codeblockDecoration: BoxDecoration(
                color: const Color(0xFFF7F8FA),
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: const Color(0xFFE8E9EB), width: 0.5),
              ),
              tableHead: TextStyle(
                color: colorScheme.onSurface,
                fontWeight: FontWeight.bold,
              ),
              tableBody: TextStyle(color: colorScheme.onSurface),
              tableBorder: TableBorder.all(
                color: const Color(0xFFDEE0E3),
                width: 0.5,
              ),
              tableCellsPadding: const EdgeInsets.all(8),
              blockquoteDecoration: BoxDecoration(
                border: Border(
                  left: BorderSide(color: colorScheme.primary, width: 3),
                ),
                color: colorScheme.primary.withValues(alpha: 0.04),
              ),
              blockquotePadding: const EdgeInsets.fromLTRB(12, 8, 12, 8),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildComposer(ColorScheme colorScheme, ArenaState arenaState) {
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 8, 12, 8),
      decoration: BoxDecoration(
        color: colorScheme.surface,
        border: Border(top: BorderSide(color: colorScheme.outline, width: 0.5)),
      ),
      child: SafeArea(
        top: false,
        child: Column(
          children: [
            // Auto turns row
            Row(
              children: [
                Text(
                  '轮次: ${_autoTurns.round()}',
                  style: TextStyle(fontSize: 12, color: colorScheme.secondary),
                ),
                Expanded(
                  child: SliderTheme(
                    data: SliderTheme.of(context).copyWith(
                      trackHeight: 2,
                      thumbShape: const RoundSliderThumbShape(
                        enabledThumbRadius: 6,
                      ),
                      overlayShape: const RoundSliderOverlayShape(
                        overlayRadius: 14,
                      ),
                    ),
                    child: Slider(
                      value: _autoTurns,
                      min: 0,
                      max: 1024,
                      divisions: 64,
                      activeColor: colorScheme.primary,
                      onChanged: (v) => setState(() => _autoTurns = v),
                      onChangeEnd: (v) {
                        _saveAutoTurns(v.round());
                      },
                    ),
                  ),
                ),
                GestureDetector(
                  onTap: () => _confirmConclude(context),
                  child: Container(
                    padding: const EdgeInsets.symmetric(
                      horizontal: 10,
                      vertical: 6,
                    ),
                    decoration: BoxDecoration(
                      border: Border.all(color: colorScheme.outline),
                      borderRadius: BorderRadius.circular(6),
                    ),
                    child: Text(
                      '结束',
                      style: TextStyle(
                        fontSize: 12,
                        color: colorScheme.secondary,
                      ),
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 6),
            // Input row
            Row(
              children: [
                Expanded(
                  child: TextField(
                    controller: _inputController,
                    maxLines: 3,
                    minLines: 1,
                    style: TextStyle(
                      color: colorScheme.onSurface,
                      fontSize: 14,
                    ),
                    decoration: InputDecoration(
                      hintText: '发送消息到群聊...',
                      filled: true,
                      fillColor: const Color(0xFFF5F6F7),
                      contentPadding: const EdgeInsets.symmetric(
                        horizontal: 14,
                        vertical: 10,
                      ),
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(20),
                        borderSide: BorderSide.none,
                      ),
                      enabledBorder: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(20),
                        borderSide: BorderSide.none,
                      ),
                      focusedBorder: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(20),
                        borderSide: BorderSide(
                          color: colorScheme.primary,
                          width: 1.5,
                        ),
                      ),
                    ),
                    textInputAction: TextInputAction.send,
                    onSubmitted: (_) => _sendMessage(),
                  ),
                ),
                const SizedBox(width: 8),
                GestureDetector(
                  onTap: arenaState.isOrchestrating ? null : _sendMessage,
                  child: Container(
                    width: 40,
                    height: 40,
                    decoration: BoxDecoration(
                      color: arenaState.isOrchestrating
                          ? colorScheme.primary.withValues(alpha: 0.5)
                          : colorScheme.primary,
                      shape: BoxShape.circle,
                    ),
                    child: const Icon(
                      Icons.send_rounded,
                      color: Colors.white,
                      size: 18,
                    ),
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  void _saveAutoTurns(int turns) {
    final arena = context.read<ArenaState>().currentArena;
    if (arena == null) return;
    arena.metadata['default_turns'] = turns;
  }

  void _confirmConclude(BuildContext context) {
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('结束讨论'),
        content: const Text('确定要结束这个群聊讨论吗？结束后将无法继续发送消息。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('取消'),
          ),
          TextButton(
            onPressed: () {
              Navigator.pop(ctx);
              context.read<ArenaState>().conclude();
            },
            child: const Text('确认结束'),
          ),
        ],
      ),
    );
  }

  void _showParticipants(
    BuildContext context,
    ArenaSession arena,
    ColorScheme colorScheme,
  ) {
    showModalBottomSheet(
      context: context,
      builder: (_) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 20, 20, 12),
              child: Text(
                '参与者 (${arena.participants.length})',
                style: TextStyle(
                  fontSize: 17,
                  fontWeight: FontWeight.w600,
                  color: colorScheme.onSurface,
                ),
              ),
            ),
            const Divider(height: 1),
            ...arena.participants.map(
              (p) => ListTile(
                leading: Container(
                  width: 36,
                  height: 36,
                  decoration: BoxDecoration(
                    color: const Color(0xFFF5F6F7),
                    borderRadius: BorderRadius.circular(10),
                  ),
                  child: Center(
                    child: Text(p.avatar, style: const TextStyle(fontSize: 18)),
                  ),
                ),
                title: Text(
                  p.name,
                  style: TextStyle(color: colorScheme.onSurface, fontSize: 14),
                ),
                subtitle: Text(
                  p.kind == 'user' ? '人类' : 'Agent',
                  style: TextStyle(color: colorScheme.secondary, fontSize: 12),
                ),
              ),
            ),
            const SizedBox(height: 12),
          ],
        ),
      ),
    );
  }
}
