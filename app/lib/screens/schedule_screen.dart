import 'package:flutter/material.dart';
import '../services/api_service.dart';

class ScheduleScreen extends StatefulWidget {
  final bool embedded;
  const ScheduleScreen({super.key, this.embedded = false});

  @override
  State<ScheduleScreen> createState() => _ScheduleScreenState();
}

class _ScheduleScreenState extends State<ScheduleScreen> {
  final ApiService _api = ApiService();
  List<Map<String, dynamic>> _schedules = [];
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    _loadSchedules();
  }

  Future<void> _loadSchedules() async {
    setState(() => _loading = true);
    final list = await _api.fetchSchedules();
    if (mounted) {
      setState(() {
        _schedules = list;
        _loading = false;
      });
    }
  }

  Future<void> _deleteSchedule(String id) async {
    final ok = await _api.deleteSchedule(id);
    if (ok) _loadSchedules();
  }

  Future<void> _toggleEnabled(Map<String, dynamic> schedule) async {
    final id = schedule['id'] as String;
    final newEnabled = !(schedule['enabled'] as bool? ?? true);
    await _api.updateSchedule(id, {'enabled': newEnabled});
    _loadSchedules();
  }

  Future<void> _runNow(String id) async {
    final ok = await _api.runSchedule(id);
    if (mounted) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text(ok ? '已触发执行' : '触发失败')));
      if (ok) _loadSchedules();
    }
  }

  void _showCreateSheet() => _showScheduleForm(null);
  void _showEditSheet(Map<String, dynamic> schedule) =>
      _showScheduleForm(schedule);

  void _showScheduleForm(Map<String, dynamic>? existing) {
    final isEdit = existing != null;
    final titleCtrl = TextEditingController(
      text: existing?['title'] as String? ?? '',
    );
    final promptCtrl = TextEditingController(
      text: existing?['prompt'] as String? ?? '',
    );
    final timeCtrl = TextEditingController(
      text: existing?['time'] as String? ?? '09:00',
    );
    String repeat = existing?['repeat'] as String? ?? 'daily';

    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (ctx) {
        return StatefulBuilder(
          builder: (ctx, setSheetState) {
            final theme = Theme.of(ctx);
            final colorScheme = theme.colorScheme;
            final bottomInset = MediaQuery.of(ctx).viewInsets.bottom;

            return Container(
              margin: EdgeInsets.only(bottom: bottomInset),
              decoration: BoxDecoration(
                color: colorScheme.surface,
                borderRadius: const BorderRadius.vertical(
                  top: Radius.circular(20),
                ),
              ),
              child: SafeArea(
                child: Padding(
                  padding: const EdgeInsets.fromLTRB(20, 16, 20, 20),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      // Handle bar
                      Center(
                        child: Container(
                          width: 36,
                          height: 4,
                          decoration: BoxDecoration(
                            color: colorScheme.outline.withValues(alpha: 0.2),
                            borderRadius: BorderRadius.circular(2),
                          ),
                        ),
                      ),
                      const SizedBox(height: 16),

                      Text(
                        isEdit ? '编辑日程' : '新建日程',
                        style: TextStyle(
                          fontSize: 18,
                          fontWeight: FontWeight.w700,
                          color: colorScheme.onSurface,
                        ),
                      ),
                      const SizedBox(height: 16),

                      // Title field
                      _buildField(colorScheme, '标题', titleCtrl, '给日程起个名字'),
                      const SizedBox(height: 12),

                      // Prompt field
                      _buildField(
                        colorScheme,
                        'AI 指令',
                        promptCtrl,
                        '要执行的 AI 任务提示词',
                        maxLines: 3,
                      ),
                      const SizedBox(height: 12),

                      // Time picker
                      Row(
                        children: [
                          Expanded(
                            child: _buildField(
                              colorScheme,
                              '执行时间',
                              timeCtrl,
                              'HH:MM',
                            ),
                          ),
                          const SizedBox(width: 12),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  '重复',
                                  style: TextStyle(
                                    fontSize: 12,
                                    color: colorScheme.secondary,
                                    fontWeight: FontWeight.w500,
                                  ),
                                ),
                                const SizedBox(height: 6),
                                Container(
                                  padding: const EdgeInsets.symmetric(
                                    horizontal: 12,
                                  ),
                                  decoration: BoxDecoration(
                                    color: colorScheme.surfaceContainerHighest
                                        .withValues(alpha: 0.5),
                                    borderRadius: BorderRadius.circular(10),
                                    border: Border.all(
                                      color: colorScheme.outline.withValues(
                                        alpha: 0.15,
                                      ),
                                    ),
                                  ),
                                  child: DropdownButtonHideUnderline(
                                    child: DropdownButton<String>(
                                      value: repeat,
                                      isExpanded: true,
                                      dropdownColor: colorScheme.surface,
                                      style: TextStyle(
                                        fontSize: 14,
                                        color: colorScheme.onSurface,
                                      ),
                                      items: const [
                                        DropdownMenuItem(
                                          value: 'once',
                                          child: Text('仅一次'),
                                        ),
                                        DropdownMenuItem(
                                          value: 'daily',
                                          child: Text('每天'),
                                        ),
                                        DropdownMenuItem(
                                          value: 'weekdays',
                                          child: Text('工作日'),
                                        ),
                                        DropdownMenuItem(
                                          value: 'weekly',
                                          child: Text('每周'),
                                        ),
                                      ],
                                      onChanged: (v) {
                                        if (v != null) {
                                          setSheetState(() => repeat = v);
                                        }
                                      },
                                    ),
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 20),

                      // Save button
                      SizedBox(
                        width: double.infinity,
                        height: 46,
                        child: ElevatedButton(
                          onPressed: () async {
                            final title = titleCtrl.text.trim();
                            if (title.isEmpty) return;
                            final body = {
                              'title': title,
                              'prompt': promptCtrl.text.trim(),
                              'time': timeCtrl.text.trim(),
                              'repeat': repeat,
                              'type': 'task',
                            };
                            if (isEdit) {
                              await _api.updateSchedule(
                                existing['id'] as String,
                                body,
                              );
                            } else {
                              await _api.createSchedule(body);
                            }
                            if (ctx.mounted) Navigator.pop(ctx);
                            _loadSchedules();
                          },
                          style: ElevatedButton.styleFrom(
                            backgroundColor: colorScheme.primary,
                            foregroundColor: colorScheme.onPrimary,
                            shape: RoundedRectangleBorder(
                              borderRadius: BorderRadius.circular(12),
                            ),
                            elevation: 0,
                          ),
                          child: Text(
                            isEdit ? '保存修改' : '创建日程',
                            style: const TextStyle(
                              fontSize: 15,
                              fontWeight: FontWeight.w600,
                            ),
                          ),
                        ),
                      ),
                      if (isEdit) ...[
                        const SizedBox(height: 12),
                        SizedBox(
                          width: double.infinity,
                          height: 46,
                          child: TextButton(
                            onPressed: () async {
                              final confirm = await showDialog<bool>(
                                context: ctx,
                                builder: (c) => AlertDialog(
                                  title: const Text('删除日程'),
                                  content: Text('确定要删除 "${titleCtrl.text}" 吗？'),
                                  actions: [
                                    TextButton(
                                      onPressed: () => Navigator.pop(c, false),
                                      child: const Text('取消'),
                                    ),
                                    TextButton(
                                      onPressed: () => Navigator.pop(c, true),
                                      child: const Text(
                                        '删除',
                                        style: TextStyle(color: Colors.red),
                                      ),
                                    ),
                                  ],
                                ),
                              );
                              if (confirm == true) {
                                await _api.deleteSchedule(
                                  existing['id'] as String,
                                );
                                if (ctx.mounted) Navigator.pop(ctx);
                                _loadSchedules();
                              }
                            },
                            style: TextButton.styleFrom(
                              foregroundColor: colorScheme.error,
                              shape: RoundedRectangleBorder(
                                borderRadius: BorderRadius.circular(12),
                              ),
                            ),
                            child: const Text(
                              '删除此日程',
                              style: TextStyle(
                                fontSize: 15,
                                fontWeight: FontWeight.w600,
                              ),
                            ),
                          ),
                        ),
                      ],
                    ],
                  ),
                ),
              ),
            );
          },
        );
      },
    );
  }

  Widget _buildField(
    ColorScheme colorScheme,
    String label,
    TextEditingController ctrl,
    String hint, {
    int maxLines = 1,
  }) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          label,
          style: TextStyle(
            fontSize: 12,
            color: colorScheme.secondary,
            fontWeight: FontWeight.w500,
          ),
        ),
        const SizedBox(height: 6),
        TextField(
          controller: ctrl,
          maxLines: maxLines,
          style: TextStyle(fontSize: 14, color: colorScheme.onSurface),
          decoration: InputDecoration(
            hintText: hint,
            hintStyle: TextStyle(
              color: colorScheme.onSurface.withValues(alpha: 0.3),
              fontSize: 14,
            ),
            filled: true,
            fillColor: colorScheme.surfaceContainerHighest.withValues(
              alpha: 0.5,
            ),
            contentPadding: const EdgeInsets.symmetric(
              horizontal: 12,
              vertical: 10,
            ),
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(10),
              borderSide: BorderSide(
                color: colorScheme.outline.withValues(alpha: 0.15),
              ),
            ),
            enabledBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(10),
              borderSide: BorderSide(
                color: colorScheme.outline.withValues(alpha: 0.15),
              ),
            ),
            focusedBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(10),
              borderSide: BorderSide(
                color: colorScheme.primary.withValues(alpha: 0.5),
              ),
            ),
          ),
        ),
      ],
    );
  }

  String _repeatLabel(String repeat) {
    switch (repeat) {
      case 'once':
        return '仅一次';
      case 'daily':
        return '每天';
      case 'weekdays':
        return '工作日';
      case 'weekly':
        return '每周';
      default:
        return repeat;
    }
  }

  String _categoryLabel(String category) {
    switch (category) {
      case 'reminder':
        return '提醒';
      case 'followup':
        return '跟进';
      case 'action':
        return '行动';
      case 'planner':
        return '规划';
      default:
        return category;
    }
  }

  String _formatEpoch(dynamic epoch) {
    if (epoch == null) return '—';
    final dt = DateTime.fromMillisecondsSinceEpoch(
      ((epoch as num).toDouble() * 1000).toInt(),
    );
    return '${dt.month}/${dt.day} ${dt.hour.toString().padLeft(2, '0')}:${dt.minute.toString().padLeft(2, '0')}';
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    Widget body;
    if (_loading) {
      body = const Center(child: CircularProgressIndicator());
    } else if (_schedules.isEmpty) {
      body = _buildEmptyState(colorScheme);
    } else {
      body = RefreshIndicator(
        onRefresh: _loadSchedules,
        child: ListView.separated(
          padding: const EdgeInsets.fromLTRB(16, 16, 16, 80),
          itemCount: _schedules.length,
          separatorBuilder: (context, index) => const SizedBox(height: 10),
          itemBuilder: (context, index) {
            final s = _schedules[index];
            return _buildScheduleCard(colorScheme, s);
          },
        ),
      );
    }

    if (widget.embedded) {
      return Stack(
        children: [
          body,
          Positioned(
            bottom: 20,
            right: 20,
            child: FloatingActionButton(
              heroTag: 'schedule_fab',
              onPressed: _showCreateSheet,
              backgroundColor: colorScheme.primary,
              foregroundColor: colorScheme.onPrimary,
              child: const Icon(Icons.add),
            ),
          ),
        ],
      );
    }

    return Scaffold(
      appBar: AppBar(title: const Text('日程')),
      body: body,
      floatingActionButton: FloatingActionButton(
        onPressed: _showCreateSheet,
        backgroundColor: colorScheme.primary,
        foregroundColor: colorScheme.onPrimary,
        child: const Icon(Icons.add),
      ),
    );
  }

  Widget _buildEmptyState(ColorScheme colorScheme) {
    return Center(
      child: Column(
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          Container(
            width: 72,
            height: 72,
            decoration: BoxDecoration(
              color: colorScheme.primary.withValues(alpha: 0.08),
              borderRadius: BorderRadius.circular(20),
            ),
            child: Icon(
              Icons.schedule_rounded,
              size: 36,
              color: colorScheme.primary,
            ),
          ),
          const SizedBox(height: 16),
          Text(
            '暂无日程',
            style: TextStyle(
              color: colorScheme.onSurface,
              fontSize: 17,
              fontWeight: FontWeight.w600,
            ),
          ),
          const SizedBox(height: 8),
          Text(
            '创建定时任务来自动化你的工作流',
            style: TextStyle(color: colorScheme.secondary, fontSize: 14),
          ),
          const SizedBox(height: 28),
          ElevatedButton.icon(
            onPressed: _showCreateSheet,
            icon: const Icon(Icons.add, size: 18),
            label: const Text('新建日程'),
          ),
        ],
      ),
    );
  }

  Widget _buildScheduleCard(ColorScheme colorScheme, Map<String, dynamic> s) {
    final id = s['id'] as String? ?? '';
    final title = s['title'] as String? ?? '无标题';
    final prompt = s['prompt'] as String? ?? '';
    final time = s['time'] as String? ?? '';
    final repeat = s['repeat'] as String? ?? 'daily';
    final enabled = s['enabled'] as bool? ?? true;
    final nextRun = s['next_run_at'];
    final lastRun = s['last_run_at'];
    final source = s['source'] as String? ?? 'manual';
    final category = s['category'] as String? ?? '';
    final isAutoGenerated = source == 'planner';

    return Dismissible(
      key: ValueKey(id),
      direction: DismissDirection.endToStart,
      background: Container(
        alignment: Alignment.centerRight,
        padding: const EdgeInsets.only(right: 20),
        decoration: BoxDecoration(
          color: Colors.red.withValues(alpha: 0.15),
          borderRadius: BorderRadius.circular(14),
        ),
        child: const Icon(Icons.delete_outlined, color: Colors.red),
      ),
      confirmDismiss: (_) async {
        return await showDialog<bool>(
          context: context,
          builder: (ctx) => AlertDialog(
            title: const Text('删除日程'),
            content: Text('确定要删除 "$title" 吗？'),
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
      },
      onDismissed: (_) => _deleteSchedule(id),
      child: GestureDetector(
        onTap: () => _showEditSheet(s),
        onLongPress: () => _runNow(id),
        child: Container(
          padding: const EdgeInsets.all(14),
          decoration: BoxDecoration(
            color: colorScheme.surface,
            borderRadius: BorderRadius.circular(14),
            border: Border.all(
              color: enabled
                  ? colorScheme.outline.withValues(alpha: 0.12)
                  : colorScheme.outline.withValues(alpha: 0.06),
              width: 0.5,
            ),
            boxShadow: [
              BoxShadow(
                color: Colors.black.withValues(alpha: 0.03),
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
                  Container(
                    width: 36,
                    height: 36,
                    decoration: BoxDecoration(
                      color: enabled
                          ? colorScheme.primary.withValues(alpha: 0.1)
                          : colorScheme.outline.withValues(alpha: 0.08),
                      borderRadius: BorderRadius.circular(10),
                    ),
                    child: Icon(
                      Icons.schedule_rounded,
                      size: 18,
                      color: enabled
                          ? colorScheme.primary
                          : colorScheme.outline,
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          title,
                          style: TextStyle(
                            fontSize: 14,
                            fontWeight: FontWeight.w600,
                            color: enabled
                                ? colorScheme.onSurface
                                : colorScheme.onSurface.withValues(alpha: 0.4),
                          ),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                        if (isAutoGenerated) ...[
                          const SizedBox(height: 4),
                          Row(
                            children: [
                              Container(
                                padding: const EdgeInsets.symmetric(
                                  horizontal: 6,
                                  vertical: 2,
                                ),
                                decoration: BoxDecoration(
                                  color: colorScheme.primary.withValues(
                                    alpha: 0.08,
                                  ),
                                  borderRadius: BorderRadius.circular(999),
                                ),
                                child: Text(
                                  '自动',
                                  style: TextStyle(
                                    fontSize: 10,
                                    fontWeight: FontWeight.w700,
                                    color: colorScheme.primary,
                                  ),
                                ),
                              ),
                              if (category.isNotEmpty) ...[
                                const SizedBox(width: 6),
                                Container(
                                  padding: const EdgeInsets.symmetric(
                                    horizontal: 6,
                                    vertical: 2,
                                  ),
                                  decoration: BoxDecoration(
                                    color: colorScheme.surfaceContainerHighest
                                        .withValues(alpha: 0.7),
                                    borderRadius: BorderRadius.circular(999),
                                  ),
                                  child: Text(
                                    _categoryLabel(category),
                                    style: TextStyle(
                                      fontSize: 10,
                                      fontWeight: FontWeight.w600,
                                      color: colorScheme.secondary,
                                    ),
                                  ),
                                ),
                              ],
                            ],
                          ),
                        ],
                        const SizedBox(height: 2),
                        Row(
                          children: [
                            Text(
                              '$time · ${_repeatLabel(repeat)}',
                              style: TextStyle(
                                fontSize: 12,
                                color: colorScheme.secondary,
                              ),
                            ),
                            if (nextRun != null) ...[
                              Text(
                                ' · 下次 ${_formatEpoch(nextRun)}',
                                style: TextStyle(
                                  fontSize: 11,
                                  color: colorScheme.secondary.withValues(
                                    alpha: 0.7,
                                  ),
                                ),
                              ),
                            ],
                          ],
                        ),
                      ],
                    ),
                  ),
                  // Run now button
                  GestureDetector(
                    onTap: () => _runNow(id),
                    child: Container(
                      width: 32,
                      height: 32,
                      decoration: BoxDecoration(
                        color: colorScheme.primary.withValues(alpha: 0.08),
                        borderRadius: BorderRadius.circular(8),
                      ),
                      child: Icon(
                        Icons.play_arrow_rounded,
                        size: 18,
                        color: colorScheme.primary,
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  // Enable/disable switch
                  SizedBox(
                    width: 42,
                    height: 24,
                    child: Switch.adaptive(
                      value: enabled,
                      onChanged: (_) => _toggleEnabled(s),
                      activeTrackColor: colorScheme.primary.withValues(
                        alpha: 0.5,
                      ),
                      activeThumbColor: colorScheme.primary,
                    ),
                  ),
                ],
              ),
              if (prompt.isNotEmpty) ...[
                const SizedBox(height: 8),
                Container(
                  width: double.infinity,
                  padding: const EdgeInsets.all(10),
                  decoration: BoxDecoration(
                    color: colorScheme.surfaceContainerHighest.withValues(
                      alpha: 0.4,
                    ),
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: Text(
                    prompt,
                    style: TextStyle(
                      fontSize: 12,
                      color: colorScheme.onSurface.withValues(alpha: 0.7),
                      height: 1.4,
                    ),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
              ],
              if (lastRun != null) ...[
                const SizedBox(height: 6),
                Text(
                  '上次执行: ${_formatEpoch(lastRun)}',
                  style: TextStyle(
                    fontSize: 11,
                    color: colorScheme.secondary.withValues(alpha: 0.6),
                  ),
                ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}
