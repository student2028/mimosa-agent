import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../models/agent_profile.dart';
import '../states/agent_state.dart';
import '../states/chat_state.dart';

/// Screen for creating or editing an Agent Profile.
class AgentProfileScreen extends StatefulWidget {
  final AgentProfile? existing; // null = create mode

  const AgentProfileScreen({super.key, this.existing});

  @override
  State<AgentProfileScreen> createState() => _AgentProfileScreenState();
}

class _AgentProfileScreenState extends State<AgentProfileScreen> {
  final _nameController = TextEditingController();
  final _tagsController = TextEditingController();
  final _promptController = TextEditingController();

  String _selectedModel = '';
  String _selectedToolSet = '';
  String _selectedAvatar = '🤖';
  bool _saving = false;

  static const _toolSetOptions = <Map<String, String>>[
    {'value': '', 'label': '默认（完整工具集）'},
    {'value': 'full', 'label': '完整工具集'},
    {'value': 'only_command', 'label': '仅命令行'},
    {'value': 'command_and_edits', 'label': '命令 + 编辑'},
    {'value': 'no_search', 'label': '无搜索'},
  ];

  // Tool permissions
  Set<String> _selectedTools = {};
  bool _allToolsMode = true; // true = no whitelist, all tools available

  // Skills (stored as skill names, matching WebUI)
  Set<String> _selectedSkills = {};

  bool get _isEditing => widget.existing != null;

  static const _avatarOptions = [
    '🤖',
    '🧠',
    '📊',
    '🔍',
    '💡',
    '🎯',
    '🛡️',
    '⚙️',
    '📝',
    '🎨',
    '🔬',
    '📈',
    '🌐',
    '💻',
    '🧪',
    '🏗️',
    '📋',
    '🎓',
    '🔧',
    '⚡',
    '🦾',
    '🧬',
    '🔮',
    '🎭',
    '📁',
    '📦',
    '✍️',
    '⏰',
    '🗂️',
    '🔒',
  ];

  @override
  void initState() {
    super.initState();
    if (_isEditing) {
      final p = widget.existing!;
      _nameController.text = p.name;
      _tagsController.text = p.tags.join(', ');
      _promptController.text = p.rolePrompt;
      _selectedModel = p.model;
      _selectedToolSet = p.toolSet;
      _selectedAvatar = p.avatar.isNotEmpty ? p.avatar : '🤖';
      _selectedTools = Set.from(p.allowedTools);
      _allToolsMode = p.allowedTools.isEmpty;
      _selectedSkills = Set.from(p.skills);
    }
  }

  @override
  void dispose() {
    _nameController.dispose();
    _tagsController.dispose();
    _promptController.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    final name = _nameController.text.trim();
    if (name.isEmpty) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('请输入 Agent 名称')));
      return;
    }

    setState(() => _saving = true);
    final agentState = context.read<AgentState>();
    final tags = _tagsController.text
        .split(',')
        .map((t) => t.trim())
        .where((t) => t.isNotEmpty)
        .toList();

    final allowedTools = _allToolsMode ? <String>[] : _selectedTools.toList();

    bool ok;
    if (_isEditing) {
      ok = await agentState.updateProfile(
        widget.existing!.agentId,
        name: name,
        model: _selectedModel,
        avatar: _selectedAvatar,
        tags: tags,
        rolePrompt: _promptController.text,
        allowedTools: allowedTools,
        skills: _selectedSkills.toList(),
        toolSet: _selectedToolSet,
      );
    } else {
      ok = await agentState.createProfile(
        name: name,
        model: _selectedModel,
        avatar: _selectedAvatar,
        tags: tags,
        rolePrompt: _promptController.text,
        allowedTools: allowedTools,
        skills: _selectedSkills.toList(),
        toolSet: _selectedToolSet,
      );
    }

    setState(() => _saving = false);
    if (!mounted) return;

    if (ok) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(_isEditing ? 'Agent 已更新' : 'Agent 已创建')),
      );
      Navigator.pop(context);
    } else {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('保存失败，请检查网络连接')));
    }
  }

  Future<void> _delete() async {
    if (!_isEditing) return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('删除 Agent'),
        content: Text('确定要删除 "${widget.existing!.name}" 吗？'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('取消'),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('删除', style: TextStyle(color: Colors.red)),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;

    final ok = await context.read<AgentState>().deleteProfile(
      widget.existing!.agentId,
    );
    if (ok && mounted) {
      Navigator.pop(context);
    }
  }



  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    return Scaffold(
      appBar: AppBar(
        title: Text(_isEditing ? '编辑 Agent' : '新建 Agent'),
        actions: _isEditing
            ? [
                IconButton(
                  icon: const Icon(Icons.delete_outline, color: Colors.red),
                  onPressed: _delete,
                ),
              ]
            : null,
      ),
      body: Column(
        children: [
          Expanded(
            child: ListView(
              padding: const EdgeInsets.fromLTRB(16, 16, 16, 24),
              children: [
                // Avatar section
                _buildSectionHeader(colorScheme, Icons.face_rounded, '头像'),
                const SizedBox(height: 8),
                _buildAvatarPicker(colorScheme),

                const SizedBox(height: 20),

                // Name & Model
                _buildSectionHeader(colorScheme, Icons.badge_rounded, '基本信息'),
                const SizedBox(height: 8),
                _buildTile(
                  colorScheme,
                  label: '名称',
                  child: _buildInput(_nameController, '例如：Analyst'),
                ),
                const SizedBox(height: 10),
                _buildTile(
                  colorScheme,
                  label: '模型',
                  subtitle: '选择此 Agent 使用的模型',
                  child: _buildModelDropdown(colorScheme),
                ),
                const SizedBox(height: 10),
                _buildTile(
                  colorScheme,
                  label: '工具能力包',
                  subtitle: '控制注册到运行时的工具集合（可与下方细粒度权限叠加）',
                  child: _buildToolSetDropdown(colorScheme),
                ),
                const SizedBox(height: 10),
                _buildTile(
                  colorScheme,
                  label: '标签',
                  subtitle: '用逗号分隔，如 review, backend',
                  child: _buildInput(
                    _tagsController,
                    '例如：review, backend, planning',
                  ),
                ),

                const SizedBox(height: 20),

                // Role prompt
                _buildSectionHeader(
                  colorScheme,
                  Icons.description_rounded,
                  '角色提示词',
                ),
                const SizedBox(height: 8),
                _buildTile(
                  colorScheme,
                  label: 'Role Prompt',
                  subtitle: '定义此 Agent 的角色、规则和工作方式',
                  child: _buildInput(
                    _promptController,
                    '描述这个 Agent 的角色、规则和工作风格...',
                    maxLines: 8,
                  ),
                ),

                const SizedBox(height: 20),

                // Tool permissions
                _buildSectionHeader(colorScheme, Icons.build_rounded, '工具权限'),
                const SizedBox(height: 8),
                _buildToolPermissions(colorScheme),

                const SizedBox(height: 20),

                // Skills binding
                _buildSectionHeader(
                  colorScheme,
                  Icons.psychology_rounded,
                  '技能绑定',
                ),
                const SizedBox(height: 8),
                _buildSkillsSection(colorScheme),
              ],
            ),
          ),

          // Bottom save button
          Container(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
            decoration: BoxDecoration(
              color: colorScheme.surface,
              border: Border(
                top: BorderSide(color: colorScheme.outline, width: 0.5),
              ),
            ),
            child: SafeArea(
              top: false,
              child: SizedBox(
                width: double.infinity,
                height: 48,
                child: ElevatedButton(
                  onPressed: _saving ? null : _save,
                  child: _saving
                      ? const SizedBox(
                          width: 20,
                          height: 20,
                          child: CircularProgressIndicator(
                            strokeWidth: 2,
                            color: Colors.white,
                          ),
                        )
                      : Text(_isEditing ? '更新 Agent' : '创建 Agent'),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }

  // ─── Tool Permissions Section ───

  Widget _buildToolPermissions(ColorScheme colorScheme) {
    return Consumer<AgentState>(
      builder: (context, agentState, _) {
        final groups = agentState.toolGroups;
        if (groups.isEmpty) {
          return Container(
            width: double.infinity,
            padding: const EdgeInsets.all(14),
            decoration: BoxDecoration(
              color: colorScheme.surface,
              borderRadius: BorderRadius.circular(14),
              border: Border.all(color: const Color(0xFFE8E9EB), width: 0.5),
            ),
            child: Text(
              '加载中...',
              style: TextStyle(color: colorScheme.secondary, fontSize: 14),
            ),
          );
        }

        // Core tools that are always enabled
        const alwaysOn = {'ask_user_question', 'finish', 'inform'};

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
              // All tools toggle
              Row(
                children: [
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          '工具权限模式',
                          style: TextStyle(
                            color: colorScheme.onSurface,
                            fontSize: 14,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          _allToolsMode ? '全部工具可用' : '仅勾选的工具可用',
                          style: TextStyle(
                            color: colorScheme.secondary,
                            fontSize: 12,
                          ),
                        ),
                      ],
                    ),
                  ),
                  Switch(
                    value: _allToolsMode,
                    onChanged: (v) => setState(() => _allToolsMode = v),
                    activeTrackColor: colorScheme.primary.withValues(alpha: 0.5),
                    activeThumbColor: colorScheme.primary,
                  ),
                ],
              ),

              if (!_allToolsMode) ...[
                const Divider(height: 20),
                // Quick actions
                Row(
                  children: [
                    _buildQuickButton(colorScheme, '全选', () {
                      setState(
                        () => _selectedTools = Set.from(
                          agentState.availableTools,
                        ),
                      );
                    }),
                    const SizedBox(width: 8),
                    _buildQuickButton(colorScheme, '全不选', () {
                      setState(() => _selectedTools.clear());
                    }),
                  ],
                ),
                const SizedBox(height: 12),
                // Tool groups
                ...groups.entries.map((entry) {
                  final groupName = entry.key;
                  final toolNames = entry.value;
                  if (toolNames.isEmpty) return const SizedBox.shrink();

                  return Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Padding(
                        padding: const EdgeInsets.only(top: 14, bottom: 8),
                        child: Row(
                          children: [
                            Container(
                              width: 3,
                              height: 14,
                              decoration: BoxDecoration(
                                color: colorScheme.primary,
                                borderRadius: BorderRadius.circular(2),
                              ),
                            ),
                            const SizedBox(width: 6),
                            Text(
                              groupName,
                              style: TextStyle(
                                fontSize: 13,
                                fontWeight: FontWeight.bold,
                                color: colorScheme.onSurface,
                                letterSpacing: 0.3,
                              ),
                            ),
                          ],
                        ),
                      ),
                      Wrap(
                        spacing: 8,
                        runSpacing: 8,
                        children: toolNames.map((toolName) {
                          final isCore = alwaysOn.contains(toolName);
                          final isSelected =
                              isCore || _selectedTools.contains(toolName);
                          return GestureDetector(
                            onTap: isCore
                                ? null
                                : () {
                                    setState(() {
                                      if (_selectedTools.contains(toolName)) {
                                        _selectedTools.remove(toolName);
                                      } else {
                                        _selectedTools.add(toolName);
                                      }
                                    });
                                  },
                            child: AnimatedContainer(
                              duration: const Duration(milliseconds: 200),
                              curve: Curves.easeOutCubic,
                              padding: const EdgeInsets.symmetric(
                                horizontal: 12,
                                vertical: 8,
                              ),
                              decoration: BoxDecoration(
                                color: isCore
                                    ? colorScheme.primary.withValues(alpha: 0.08)
                                    : isSelected
                                        ? colorScheme.primary.withValues(alpha: 0.12)
                                        : colorScheme.onSurface.withValues(alpha: 0.04),
                                borderRadius: BorderRadius.circular(10),
                                border: Border.all(
                                  color: isCore
                                      ? colorScheme.primary.withValues(alpha: 0.3)
                                      : isSelected
                                          ? colorScheme.primary.withValues(alpha: 0.5)
                                          : colorScheme.outline.withValues(alpha: 0.2),
                                  width: isSelected || isCore ? 1.5 : 1.0,
                                ),
                              ),
                              child: Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  if (isSelected || isCore)
                                    Padding(
                                      padding: const EdgeInsets.only(right: 6),
                                      child: Icon(
                                        Icons.check_circle_rounded,
                                        size: 16,
                                        color: colorScheme.primary,
                                      ),
                                    ),
                                  Text(
                                    toolName,
                                    style: TextStyle(
                                      fontSize: 13,
                                      fontWeight: isSelected || isCore
                                          ? FontWeight.w600
                                          : FontWeight.w500,
                                      color: isCore || isSelected
                                          ? colorScheme.primary
                                          : colorScheme.onSurface.withValues(alpha: 0.7),
                                    ),
                                  ),
                                  if (isCore)
                                    Padding(
                                      padding: const EdgeInsets.only(left: 6),
                                      child: Icon(
                                        Icons.lock_rounded,
                                        size: 14,
                                        color: colorScheme.primary.withValues(alpha: 0.7),
                                      ),
                                    ),
                                ],
                              ),
                            ),
                          );
                        }).toList(),
                      ),
                    ],
                  );
                }),
                const SizedBox(height: 8),
                Text(
                  '已选 ${_selectedTools.length + alwaysOn.length} 个工具（含 ${alwaysOn.length} 个核心工具）',
                  style: TextStyle(color: colorScheme.secondary, fontSize: 12),
                ),
              ],
            ],
          ),
        );
      },
    );
  }

  Widget _buildQuickButton(
    ColorScheme colorScheme,
    String label,
    VoidCallback onTap,
  ) {
    return GestureDetector(
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
        decoration: BoxDecoration(
          color: colorScheme.primary.withValues(alpha: 0.08),
          borderRadius: BorderRadius.circular(8),
        ),
        child: Text(
          label,
          style: TextStyle(
            color: colorScheme.primary,
            fontSize: 12,
            fontWeight: FontWeight.w600,
          ),
        ),
      ),
    );
  }

  // ─── Skills Section (checkbox-based, matching WebUI) ───

  Widget _buildSkillsSection(ColorScheme colorScheme) {
    final agentState = context.read<AgentState>();
    final skills = agentState.availableSkills;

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
          Row(
            children: [
              Icon(Icons.extension_rounded, size: 16, color: colorScheme.primary),
              const SizedBox(width: 6),
              Text(
                '技能绑定',
                style: TextStyle(
                  color: colorScheme.onSurface,
                  fontSize: 14,
                  fontWeight: FontWeight.w600,
                ),
              ),
              const Spacer(),
              if (_selectedSkills.isNotEmpty)
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                  decoration: BoxDecoration(
                    color: colorScheme.primary.withValues(alpha: 0.1),
                    borderRadius: BorderRadius.circular(10),
                  ),
                  child: Text(
                    '已选 ${_selectedSkills.length}',
                    style: TextStyle(
                      fontSize: 11,
                      color: colorScheme.primary,
                      fontWeight: FontWeight.w500,
                    ),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 2),
          Text(
            '选择要绑定的技能，留空则使用全局技能',
            style: TextStyle(color: colorScheme.secondary, fontSize: 12),
          ),
          const SizedBox(height: 12),

          if (skills.isEmpty)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 12),
              child: Center(
                child: Text(
                  '暂无可用技能',
                  style: TextStyle(color: colorScheme.secondary, fontSize: 13),
                ),
              ),
            )
          else
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: skills.map((skill) {
                final name = skill['name'] as String? ?? '';
                final desc = skill['description'] as String? ?? '';
                final isSelected = _selectedSkills.contains(name);
                return GestureDetector(
                  onTap: () {
                    setState(() {
                      if (isSelected) {
                        _selectedSkills.remove(name);
                      } else {
                        _selectedSkills.add(name);
                      }
                    });
                  },
                  child: AnimatedContainer(
                    duration: const Duration(milliseconds: 200),
                    curve: Curves.easeOutCubic,
                    padding: const EdgeInsets.symmetric(
                      horizontal: 12,
                      vertical: 8,
                    ),
                    decoration: BoxDecoration(
                      color: isSelected
                          ? colorScheme.primary.withValues(alpha: 0.1)
                          : colorScheme.surfaceContainerHighest.withValues(alpha: 0.5),
                      borderRadius: BorderRadius.circular(10),
                      border: Border.all(
                        color: isSelected
                            ? colorScheme.primary.withValues(alpha: 0.4)
                            : colorScheme.outline.withValues(alpha: 0.15),
                        width: 1,
                      ),
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Icon(
                          isSelected
                              ? Icons.check_circle_rounded
                              : Icons.circle_outlined,
                          size: 16,
                          color: isSelected
                              ? colorScheme.primary
                              : colorScheme.onSurface.withValues(alpha: 0.3),
                        ),
                        const SizedBox(width: 6),
                        Text(
                          name,
                          style: TextStyle(
                            fontSize: 13,
                            fontWeight: isSelected
                                ? FontWeight.w600
                                : FontWeight.w400,
                            color: isSelected
                                ? colorScheme.primary
                                : colorScheme.onSurface,
                          ),
                        ),
                        if (desc.isNotEmpty) ...[
                          const SizedBox(width: 4),
                          Flexible(
                            child: Text(
                              '($desc)',
                              style: TextStyle(
                                fontSize: 11,
                                color: colorScheme.secondary,
                              ),
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                        ],
                      ],
                    ),
                  ),
                );
              }).toList(),
            ),
        ],
      ),
    );
  }

  // ─── Common Builders ───

  Widget _buildSectionHeader(
    ColorScheme colorScheme,
    IconData icon,
    String title,
  ) {
    return Row(
      children: [
        Container(
          width: 28,
          height: 28,
          decoration: BoxDecoration(
            color: colorScheme.primary.withValues(alpha: 0.08),
            borderRadius: BorderRadius.circular(8),
          ),
          child: Icon(icon, size: 16, color: colorScheme.primary),
        ),
        const SizedBox(width: 10),
        Text(
          title,
          style: TextStyle(
            fontSize: 16,
            fontWeight: FontWeight.w600,
            color: colorScheme.onSurface,
          ),
        ),
      ],
    );
  }

  Widget _buildTile(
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

  Widget _buildInput(
    TextEditingController controller,
    String hint, {
    int maxLines = 1,
  }) {
    final colorScheme = Theme.of(context).colorScheme;
    return TextField(
      controller: controller,
      maxLines: maxLines,
      style: TextStyle(color: colorScheme.onSurface, fontSize: 14, height: 1.5),
      decoration: InputDecoration(
        hintText: hint,
        filled: true,
        fillColor: const Color(0xFFF5F6F7),
        contentPadding: EdgeInsets.symmetric(
          horizontal: 14,
          vertical: maxLines > 1 ? 12 : 0,
        ),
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
      ),
    );
  }

  Widget _buildAvatarPicker(ColorScheme colorScheme) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: colorScheme.surface,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: const Color(0xFFE8E9EB), width: 0.5),
      ),
      child: Wrap(
        spacing: 10,
        runSpacing: 10,
        children: _avatarOptions.map((emoji) {
          final isSelected = emoji == _selectedAvatar;
          return GestureDetector(
            onTap: () => setState(() => _selectedAvatar = emoji),
            child: AnimatedContainer(
              duration: const Duration(milliseconds: 150),
              width: 44,
              height: 44,
              decoration: BoxDecoration(
                color: isSelected
                    ? colorScheme.primary.withValues(alpha: 0.12)
                    : const Color(0xFFF5F6F7),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(
                  color: isSelected ? colorScheme.primary : Colors.transparent,
                  width: 2,
                ),
              ),
              child: Center(
                child: Text(emoji, style: const TextStyle(fontSize: 22)),
              ),
            ),
          );
        }).toList(),
      ),
    );
  }

  Widget _buildToolSetDropdown(ColorScheme colorScheme) {
    final hasValue = _toolSetOptions.any((o) => o['value'] == _selectedToolSet);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12),
      decoration: BoxDecoration(
        color: const Color(0xFFF5F6F7),
        borderRadius: BorderRadius.circular(10),
      ),
      child: DropdownButtonHideUnderline(
        child: DropdownButton<String>(
          value: hasValue ? _selectedToolSet : '',
          isExpanded: true,
          style: TextStyle(color: colorScheme.onSurface, fontSize: 14),
          dropdownColor: colorScheme.surface,
          items: _toolSetOptions
              .map(
                (o) => DropdownMenuItem(
                  value: o['value']!,
                  child: Text(o['label']!),
                ),
              )
              .toList(),
          onChanged: (val) {
            if (val != null) setState(() => _selectedToolSet = val);
          },
        ),
      ),
    );
  }

  Widget _buildModelDropdown(ColorScheme colorScheme) {
    return Consumer<ChatState>(
      builder: (context, chatState, _) {
        final models = chatState.availableModels;
        if (models.isEmpty) {
          return Text(
            '暂无可用模型',
            style: TextStyle(color: colorScheme.secondary, fontSize: 14),
          );
        }
        // Ensure _selectedModel has a value
        if (_selectedModel.isEmpty && models.isNotEmpty) {
          _selectedModel = models.first['id'] ?? '';
        }
        return Container(
          padding: const EdgeInsets.symmetric(horizontal: 12),
          decoration: BoxDecoration(
            color: const Color(0xFFF5F6F7),
            borderRadius: BorderRadius.circular(10),
          ),
          child: DropdownButtonHideUnderline(
            child: DropdownButton<String>(
              value: models.any((m) => m['id'] == _selectedModel)
                  ? _selectedModel
                  : null,
              isExpanded: true,
              hint: Text(
                '选择模型',
                style: TextStyle(color: colorScheme.secondary),
              ),
              style: TextStyle(color: colorScheme.onSurface, fontSize: 14),
              dropdownColor: colorScheme.surface,
              items: models.map<DropdownMenuItem<String>>((m) {
                final id = m['id'] ?? '';
                final label = (m['label'] ?? id) as String;
                return DropdownMenuItem(value: id, child: Text(label));
              }).toList(),
              onChanged: (val) {
                if (val != null) setState(() => _selectedModel = val);
              },
            ),
          ),
        );
      },
    );
  }
}
