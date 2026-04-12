import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../models/agent_profile.dart';
import '../states/agent_state.dart';
import '../states/arena_state.dart';
import 'arena_chat_screen.dart';

/// 3-step wizard to create a Group Chat (Arena).
class CreateArenaScreen extends StatefulWidget {
  const CreateArenaScreen({super.key});

  @override
  State<CreateArenaScreen> createState() => _CreateArenaScreenState();
}

class _CreateArenaScreenState extends State<CreateArenaScreen> {
  int _currentStep = 0;
  final _titleController = TextEditingController();
  final _goalController = TextEditingController();
  String _policy = 'handoff';
  bool _includeUser = true;
  final _userNameController = TextEditingController(text: 'User');
  final Set<String> _selectedAgentIds = {};
  bool _creating = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      context.read<AgentState>().loadProfiles();
    });
  }

  @override
  void dispose() {
    _titleController.dispose();
    _goalController.dispose();
    _userNameController.dispose();
    super.dispose();
  }

  List<AgentProfile> get _selectedAgents {
    final profiles = context.read<AgentState>().profiles;
    return profiles
        .where((p) => _selectedAgentIds.contains(p.agentId))
        .toList();
  }

  Future<void> _create() async {
    if (_selectedAgentIds.isEmpty) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('请至少选择一个 Agent')));
      return;
    }

    setState(() => _creating = true);

    final participants = <Map<String, dynamic>>[];

    // Add user participant
    if (_includeUser) {
      participants.add({
        'name': _userNameController.text.trim().isNotEmpty
            ? _userNameController.text.trim()
            : 'User',
        'kind': 'user',
      });
    }

    // Add selected agent participants
    for (final agentId in _selectedAgentIds) {
      participants.add({'agent_profile_id': agentId});
    }

    final arenaState = context.read<ArenaState>();
    final arena = await arenaState.createArena(
      title: _titleController.text.trim().isNotEmpty
          ? _titleController.text.trim()
          : 'Group Chat',
      goal: _goalController.text.trim(),
      policy: _policy,
      participants: participants,
    );

    setState(() => _creating = false);
    if (!mounted) return;

    if (arena != null) {
      Navigator.pushReplacement(
        context,
        MaterialPageRoute(builder: (_) => const ArenaChatScreen()),
      );
    } else {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('创建失败，请检查网络连接')));
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    return Scaffold(
      appBar: AppBar(title: const Text('创建群聊')),
      body: Column(
        children: [
          // Stepper indicator
          _buildStepIndicator(colorScheme),

          // Step content
          Expanded(
            child: IndexedStack(
              index: _currentStep,
              children: [
                _buildStep1AgentSelection(colorScheme),
                _buildStep2Setup(colorScheme),
                _buildStep3Review(colorScheme),
              ],
            ),
          ),

          // Bottom navigation
          _buildBottomBar(colorScheme),
        ],
      ),
    );
  }

  Widget _buildStepIndicator(ColorScheme colorScheme) {
    final steps = ['选择成员', '设置', '确认'];
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 16),
      decoration: BoxDecoration(
        color: colorScheme.surface,
        border: Border(
          bottom: BorderSide(color: colorScheme.outline, width: 0.5),
        ),
      ),
      child: Row(
        children: List.generate(steps.length, (i) {
          final isActive = i == _currentStep;
          final isDone = i < _currentStep;
          return Expanded(
            child: Row(
              children: [
                Container(
                  width: 28,
                  height: 28,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    color: isActive
                        ? colorScheme.primary
                        : isDone
                        ? colorScheme.primary.withValues(alpha: 0.15)
                        : const Color(0xFFF5F6F7),
                  ),
                  child: Center(
                    child: isDone
                        ? Icon(
                            Icons.check,
                            size: 16,
                            color: colorScheme.primary,
                          )
                        : Text(
                            '${i + 1}',
                            style: TextStyle(
                              color: isActive
                                  ? Colors.white
                                  : colorScheme.secondary,
                              fontSize: 13,
                              fontWeight: FontWeight.w600,
                            ),
                          ),
                  ),
                ),
                const SizedBox(width: 6),
                Text(
                  steps[i],
                  style: TextStyle(
                    color: isActive
                        ? colorScheme.onSurface
                        : colorScheme.secondary,
                    fontSize: 13,
                    fontWeight: isActive ? FontWeight.w600 : FontWeight.w400,
                  ),
                ),
                if (i < steps.length - 1)
                  Expanded(
                    child: Container(
                      height: 1,
                      margin: const EdgeInsets.symmetric(horizontal: 8),
                      color: isDone
                          ? colorScheme.primary.withValues(alpha: 0.3)
                          : const Color(0xFFE8E9EB),
                    ),
                  ),
              ],
            ),
          );
        }),
      ),
    );
  }

  Widget _buildStep1AgentSelection(ColorScheme colorScheme) {
    return Consumer<AgentState>(
      builder: (context, agentState, _) {
        if (agentState.isLoading) {
          return Center(
            child: CircularProgressIndicator(color: colorScheme.primary),
          );
        }

        final agents = agentState.profiles;
        return ListView(
          padding: const EdgeInsets.all(16),
          children: [
            // Selected chips
            if (_selectedAgentIds.isNotEmpty) ...[
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: _selectedAgents
                    .map(
                      (a) => Chip(
                        avatar: Text(
                          a.avatar,
                          style: const TextStyle(fontSize: 16),
                        ),
                        label: Text(
                          a.name,
                          style: const TextStyle(fontSize: 13),
                        ),
                        deleteIcon: const Icon(Icons.close, size: 16),
                        onDeleted: () =>
                            setState(() => _selectedAgentIds.remove(a.agentId)),
                        backgroundColor: colorScheme.primary.withValues(
                          alpha: 0.08,
                        ),
                        side: BorderSide.none,
                      ),
                    )
                    .toList(),
              ),
              const SizedBox(height: 16),
            ],

            // Agent list
            if (agents.isEmpty)
              _buildEmptyHint(colorScheme, '还没有 Agent，请先创建一个')
            else
              ...agents.map((agent) {
                final isSelected = _selectedAgentIds.contains(agent.agentId);
                return _buildAgentTile(agent, isSelected, colorScheme);
              }),

            const SizedBox(height: 16),

            // User participant toggle
            Container(
              padding: const EdgeInsets.all(14),
              decoration: BoxDecoration(
                color: colorScheme.surface,
                borderRadius: BorderRadius.circular(14),
                border: Border.all(color: const Color(0xFFE8E9EB), width: 0.5),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Text('👤 ', style: TextStyle(fontSize: 18)),
                      Text(
                        '人类参与者',
                        style: TextStyle(
                          fontWeight: FontWeight.w600,
                          color: colorScheme.onSurface,
                        ),
                      ),
                      const Spacer(),
                      Switch(
                        value: _includeUser,
                        onChanged: (v) => setState(() => _includeUser = v),
                        activeColor: colorScheme.primary,
                      ),
                    ],
                  ),
                  if (_includeUser) ...[
                    const SizedBox(height: 8),
                    TextField(
                      controller: _userNameController,
                      style: TextStyle(
                        color: colorScheme.onSurface,
                        fontSize: 14,
                      ),
                      decoration: InputDecoration(
                        hintText: '用户名称',
                        filled: true,
                        fillColor: const Color(0xFFF5F6F7),
                        contentPadding: const EdgeInsets.symmetric(
                          horizontal: 14,
                        ),
                        border: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(10),
                          borderSide: BorderSide.none,
                        ),
                      ),
                    ),
                  ],
                ],
              ),
            ),
          ],
        );
      },
    );
  }

  Widget _buildAgentTile(
    AgentProfile agent,
    bool isSelected,
    ColorScheme colorScheme,
  ) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: InkWell(
        borderRadius: BorderRadius.circular(14),
        onTap: () {
          setState(() {
            if (isSelected) {
              _selectedAgentIds.remove(agent.agentId);
            } else {
              _selectedAgentIds.add(agent.agentId);
            }
          });
        },
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 150),
          padding: const EdgeInsets.all(14),
          decoration: BoxDecoration(
            color: isSelected
                ? colorScheme.primary.withValues(alpha: 0.06)
                : colorScheme.surface,
            borderRadius: BorderRadius.circular(14),
            border: Border.all(
              color: isSelected
                  ? colorScheme.primary.withValues(alpha: 0.4)
                  : const Color(0xFFE8E9EB),
              width: isSelected ? 1.5 : 0.5,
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
              if (isSelected)
                Icon(Icons.check_circle, color: colorScheme.primary, size: 22),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildStep2Setup(ColorScheme colorScheme) {
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        _buildFormTile(
          colorScheme,
          label: '标题',
          child: TextField(
            controller: _titleController,
            style: TextStyle(color: colorScheme.onSurface, fontSize: 14),
            decoration: _inputDecoration('例如：代码审查讨论', colorScheme),
          ),
        ),
        const SizedBox(height: 12),
        _buildFormTile(
          colorScheme,
          label: '目标',
          subtitle: 'Agents 应当讨论或完成什么',
          child: TextField(
            controller: _goalController,
            maxLines: 3,
            style: TextStyle(color: colorScheme.onSurface, fontSize: 14),
            decoration: _inputDecoration('描述讨论的目标...', colorScheme),
          ),
        ),
        const SizedBox(height: 12),
        _buildFormTile(
          colorScheme,
          label: '策略',
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 12),
            decoration: BoxDecoration(
              color: const Color(0xFFF5F6F7),
              borderRadius: BorderRadius.circular(10),
            ),
            child: DropdownButtonHideUnderline(
              child: DropdownButton<String>(
                value: _policy,
                isExpanded: true,
                style: TextStyle(color: colorScheme.onSurface, fontSize: 14),
                dropdownColor: colorScheme.surface,
                items: const [
                  DropdownMenuItem(
                    value: 'handoff',
                    child: Text('Handoff (Agents 决定下位发言人)'),
                  ),
                  DropdownMenuItem(
                    value: 'round_robin',
                    child: Text('Round Robin (轮流发言)'),
                  ),
                  DropdownMenuItem(
                    value: 'manual',
                    child: Text('Manual (手动控制)'),
                  ),
                ],
                onChanged: (val) {
                  if (val != null) setState(() => _policy = val);
                },
              ),
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildStep3Review(ColorScheme colorScheme) {
    final agents = _selectedAgents;
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        _buildFormTile(
          colorScheme,
          label: '群聊概要',
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              _reviewRow(
                '标题',
                _titleController.text.trim().isEmpty
                    ? 'Group Chat'
                    : _titleController.text.trim(),
                colorScheme,
              ),
              _reviewRow(
                '目标',
                _goalController.text.trim().isEmpty
                    ? '(未设置)'
                    : _goalController.text.trim(),
                colorScheme,
              ),
              _reviewRow(
                '策略',
                _policy == 'handoff'
                    ? 'Handoff'
                    : _policy == 'round_robin'
                    ? 'Round Robin'
                    : 'Manual',
                colorScheme,
              ),
              const SizedBox(height: 12),
              Text(
                '参与者',
                style: TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w600,
                  color: colorScheme.onSurface,
                ),
              ),
              const SizedBox(height: 8),
              if (_includeUser)
                _participantChip(
                  '👤',
                  _userNameController.text.trim().isEmpty
                      ? 'User'
                      : _userNameController.text.trim(),
                  colorScheme,
                ),
              ...agents.map(
                (a) => _participantChip(
                  a.avatar,
                  '${a.name} (${a.model.split('/').last})',
                  colorScheme,
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _reviewRow(String label, String value, ColorScheme colorScheme) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 50,
            child: Text(
              label,
              style: TextStyle(color: colorScheme.secondary, fontSize: 13),
            ),
          ),
          Expanded(
            child: Text(
              value,
              style: TextStyle(color: colorScheme.onSurface, fontSize: 14),
            ),
          ),
        ],
      ),
    );
  }

  Widget _participantChip(String avatar, String name, ColorScheme colorScheme) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Row(
        children: [
          Text(avatar, style: const TextStyle(fontSize: 18)),
          const SizedBox(width: 8),
          Text(
            name,
            style: TextStyle(color: colorScheme.onSurface, fontSize: 14),
          ),
        ],
      ),
    );
  }

  Widget _buildFormTile(
    ColorScheme colorScheme, {
    required String label,
    String? subtitle,
    required Widget child,
  }) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: colorScheme.surface,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: const Color(0xFFE8E9EB), width: 0.5),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: 0.02),
            blurRadius: 8,
            offset: const Offset(0, 2),
          ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            label,
            style: TextStyle(
              color: colorScheme.onSurface,
              fontSize: 14,
              fontWeight: FontWeight.w600,
            ),
          ),
          if (subtitle != null)
            Padding(
              padding: const EdgeInsets.only(top: 2),
              child: Text(
                subtitle,
                style: TextStyle(color: colorScheme.secondary, fontSize: 12),
              ),
            ),
          const SizedBox(height: 10),
          child,
        ],
      ),
    );
  }

  InputDecoration _inputDecoration(String hint, ColorScheme colorScheme) {
    return InputDecoration(
      hintText: hint,
      filled: true,
      fillColor: const Color(0xFFF5F6F7),
      contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
      border: OutlineInputBorder(
        borderRadius: BorderRadius.circular(10),
        borderSide: BorderSide.none,
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(10),
        borderSide: BorderSide.none,
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(10),
        borderSide: BorderSide(color: colorScheme.primary, width: 1.5),
      ),
    );
  }

  Widget _buildEmptyHint(ColorScheme colorScheme, String text) {
    return Container(
      padding: const EdgeInsets.all(24),
      alignment: Alignment.center,
      child: Column(
        children: [
          Icon(Icons.smart_toy_outlined, size: 48, color: Colors.grey[300]),
          const SizedBox(height: 12),
          Text(
            text,
            style: TextStyle(color: colorScheme.secondary, fontSize: 14),
          ),
        ],
      ),
    );
  }

  Widget _buildBottomBar(ColorScheme colorScheme) {
    return Container(
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
      decoration: BoxDecoration(
        color: colorScheme.surface,
        border: Border(top: BorderSide(color: colorScheme.outline, width: 0.5)),
      ),
      child: SafeArea(
        top: false,
        child: Row(
          children: [
            if (_currentStep > 0)
              OutlinedButton(
                onPressed: () => setState(() => _currentStep--),
                style: OutlinedButton.styleFrom(
                  foregroundColor: colorScheme.onSurface,
                  side: BorderSide(color: colorScheme.outline),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(8),
                  ),
                  padding: const EdgeInsets.symmetric(
                    horizontal: 20,
                    vertical: 12,
                  ),
                ),
                child: const Text('上一步'),
              ),
            const Spacer(),
            if (_currentStep < 2)
              ElevatedButton(
                onPressed: () {
                  if (_currentStep == 0 && _selectedAgentIds.isEmpty) {
                    ScaffoldMessenger.of(context).showSnackBar(
                      const SnackBar(content: Text('请至少选择一个 Agent')),
                    );
                    return;
                  }
                  setState(() => _currentStep++);
                },
                child: const Text('下一步'),
              )
            else
              ElevatedButton(
                onPressed: _creating ? null : _create,
                child: _creating
                    ? const SizedBox(
                        width: 20,
                        height: 20,
                        child: CircularProgressIndicator(
                          strokeWidth: 2,
                          color: Colors.white,
                        ),
                      )
                    : const Text('创建群聊'),
              ),
          ],
        ),
      ),
    );
  }
}
