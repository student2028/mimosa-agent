import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../states/agent_state.dart';
import '../states/chat_state.dart';

class AgentPickerSheet extends StatefulWidget {
  final void Function(String? agentId, List<String>? allowedTools)
  onChatCreated;

  const AgentPickerSheet({super.key, required this.onChatCreated});

  @override
  State<AgentPickerSheet> createState() => _AgentPickerSheetState();
}

class _AgentPickerSheetState extends State<AgentPickerSheet> {
  String? _selectedAgentId; // null = Base Assistant
  Set<String> _selectedTools = {};
  bool _toolsExpanded = false;

  @override
  void initState() {
    super.initState();
    // Pre-select all non-core tools by default
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final chatState = context.read<ChatState>();
      setState(() {
        _selectedTools = chatState.availableTools
            .where((t) => t['is_core'] != true)
            .map((t) => t['name'] as String)
            .toSet();
      });
    });
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;
    // Keep context.watch so the sheet rebuilds when agents/tools load from API.
    // The _dependents.isEmpty fix is in the onPressed callback (addPostFrameCallback)
    // which delays notifyListeners until after the sheet is fully disposed.
    final agentState = context.watch<AgentState>();
    final chatState = context.watch<ChatState>();

    return Container(
      padding: const EdgeInsets.only(top: 20),
      // Leave space for keyboard if needed, but not primarily needed here
      decoration: BoxDecoration(
        color: colorScheme.surface,
        borderRadius: const BorderRadius.vertical(top: Radius.circular(20)),
      ),
      child: SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 20),
              child: Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text(
                    '新建对话',
                    style: TextStyle(
                      fontSize: 18,
                      fontWeight: FontWeight.w600,
                      color: colorScheme.onSurface,
                    ),
                  ),
                  IconButton(
                    icon: Icon(Icons.close, color: colorScheme.secondary),
                    onPressed: () => Navigator.pop(context),
                  ),
                ],
              ),
            ),
            const Divider(height: 20),

            // Agent Selection Dropdown/List
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 8),
              child: Text(
                '选择扮演角色 (Agent)',
                style: TextStyle(
                  fontSize: 14,
                  fontWeight: FontWeight.w500,
                  color: colorScheme.secondary,
                ),
              ),
            ),

            Container(
              height: 140, // Horizontal scroll for agents
              padding: const EdgeInsets.symmetric(horizontal: 16),
              child: ListView(
                scrollDirection: Axis.horizontal,
                children: [
                  // Base Assistant
                  _AgentCard(
                    title: '基础助手 (无预设)',
                    subtitle: '默认通用助手',
                    icon: '🤖',
                    isSelected: _selectedAgentId == null,
                    onTap: () => setState(() => _selectedAgentId = null),
                    theme: theme,
                  ),
                  // Custom Agents
                  ...agentState.profiles.map(
                    (agent) => _AgentCard(
                      title: agent.name,
                      subtitle: agent.rolePrompt.isNotEmpty
                          ? agent.rolePrompt
                          : '自定义角色',
                      icon: agent.avatar.isNotEmpty ? agent.avatar : '👤',
                      isSelected: _selectedAgentId == agent.agentId,
                      onTap: () =>
                          setState(() => _selectedAgentId = agent.agentId),
                      theme: theme,
                    ),
                  ),
                ],
              ),
            ),

            const SizedBox(height: 16),

            // Capabilities (Tools/Skills) configuration
            Theme(
              data: theme.copyWith(dividerColor: Colors.transparent),
              child: ExpansionTile(
                initiallyExpanded: _toolsExpanded,
                onExpansionChanged: (v) => setState(() => _toolsExpanded = v),
                tilePadding: const EdgeInsets.symmetric(horizontal: 20),
                title: Text(
                  '配置模型能力 (Capabilities)',
                  style: TextStyle(
                    fontSize: 14,
                    fontWeight: FontWeight.w500,
                    color: colorScheme.secondary,
                  ),
                ),
                subtitle: Text(
                  '已启用 ${_selectedTools.length} 个非基础能力',
                  style: TextStyle(fontSize: 12, color: colorScheme.primary),
                ),
                children: [
                  Container(
                    constraints: const BoxConstraints(maxHeight: 250),
                    child: SingleChildScrollView(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 20,
                        vertical: 8,
                      ),
                      child: Column(
                        children: chatState.availableTools
                            .where((t) => t['is_core'] != true)
                            .map((tool) {
                              final name = tool['name'] as String;
                              final desc = tool['description'] ?? '';
                              final isSelected = _selectedTools.contains(name);

                              return CheckboxListTile(
                                contentPadding: EdgeInsets.zero,
                                title: Text(
                                  name,
                                  style: const TextStyle(
                                    fontSize: 14,
                                    fontWeight: FontWeight.w500,
                                  ),
                                ),
                                subtitle: Text(
                                  desc,
                                  style: TextStyle(
                                    fontSize: 12,
                                    color: colorScheme.onSurface.withValues(
                                      alpha: 0.6,
                                    ),
                                  ),
                                  maxLines: 2,
                                  overflow: TextOverflow.ellipsis,
                                ),
                                value: isSelected,
                                activeColor: colorScheme.primary,
                                onChanged: (val) {
                                  setState(() {
                                    if (val == true) {
                                      _selectedTools.add(name);
                                    } else {
                                      _selectedTools.remove(name);
                                    }
                                  });
                                },
                              );
                            })
                            .toList(),
                      ),
                    ),
                  ),
                ],
              ),
            ),

            const SizedBox(height: 16),

            Padding(
              padding: const EdgeInsets.all(20),
              child: ElevatedButton(
                style: ElevatedButton.styleFrom(
                  backgroundColor: colorScheme.primary,
                  foregroundColor: colorScheme.onPrimary,
                  padding: const EdgeInsets.symmetric(vertical: 16),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(12),
                  ),
                  elevation: 0,
                ),
                onPressed: () {
                  final agentId = _selectedAgentId;
                  final tools = _selectedTools.toList();
                  Navigator.pop(context);
                  // Delay callback to next frame so the sheet's Element is
                  // fully disposed before notifyListeners is called.
                  WidgetsBinding.instance.addPostFrameCallback((_) {
                    widget.onChatCreated(agentId, tools);
                  });
                },
                child: const Text(
                  '开始对话',
                  style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _AgentCard extends StatelessWidget {
  final String title;
  final String subtitle;
  final String icon;
  final bool isSelected;
  final VoidCallback onTap;
  final ThemeData theme;

  const _AgentCard({
    required this.title,
    required this.subtitle,
    required this.icon,
    required this.isSelected,
    required this.onTap,
    required this.theme,
  });

  @override
  Widget build(BuildContext context) {
    final colorScheme = theme.colorScheme;
    return GestureDetector(
      onTap: onTap,
      child: Container(
        width: 140,
        margin: const EdgeInsets.only(right: 12),
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          color: isSelected
              ? colorScheme.primary.withValues(alpha: 0.1)
              : colorScheme.surface,
          borderRadius: BorderRadius.circular(16),
          border: Border.all(
            color: isSelected
                ? colorScheme.primary
                : colorScheme.onSurface.withValues(alpha: 0.1),
            width: isSelected ? 2 : 1,
          ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Container(
              padding: const EdgeInsets.all(8),
              decoration: BoxDecoration(
                color: isSelected ? Colors.white : const Color(0xFFF5F6F7),
                borderRadius: BorderRadius.circular(10),
              ),
              child: Text(icon, style: const TextStyle(fontSize: 24)),
            ),
            const Spacer(),
            Text(
              title,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                fontSize: 14,
                fontWeight: FontWeight.w600,
                color: colorScheme.onSurface,
              ),
            ),
            const SizedBox(height: 4),
            Text(
              subtitle,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 11, color: colorScheme.secondary),
            ),
          ],
        ),
      ),
    );
  }
}
