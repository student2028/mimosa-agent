import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../models/user_schedule.dart';
import '../states/schedule_state.dart';

/// Create or edit a user schedule (simple time + repeat).
class ScheduleEditorScreen extends StatefulWidget {
  final UserSchedule? existing;

  const ScheduleEditorScreen({super.key, this.existing});

  @override
  State<ScheduleEditorScreen> createState() => _ScheduleEditorScreenState();
}

class _ScheduleEditorScreenState extends State<ScheduleEditorScreen> {
  final _titleController = TextEditingController();
  final _promptController = TextEditingController();

  String _type = 'task';
  String _repeat = 'daily';
  TimeOfDay _time = const TimeOfDay(hour: 9, minute: 0);
  DateTime? _date;
  bool _saving = false;

  bool get _isEditing => widget.existing != null;

  static const _repeatOptions = [
    ('daily', '每天'),
    ('weekdays', '工作日'),
    ('weekly', '每周'),
    ('once', '一次'),
  ];

  @override
  void initState() {
    super.initState();
    final p = widget.existing;
    if (p != null) {
      _titleController.text = p.title;
      _promptController.text = p.prompt;
      _type = p.type;
      _repeat = p.repeat;
      final parts = p.time.split(':');
      if (parts.length >= 2) {
        _time = TimeOfDay(
          hour: int.tryParse(parts[0]) ?? 9,
          minute: int.tryParse(parts[1]) ?? 0,
        );
      }
      if (p.date.isNotEmpty) {
        final d = DateTime.tryParse(p.date);
        if (d != null) _date = d;
      }
    }
  }

  @override
  void dispose() {
    _titleController.dispose();
    _promptController.dispose();
    super.dispose();
  }

  String _formatTime(TimeOfDay t) {
    final h = t.hour.toString().padLeft(2, '0');
    final m = t.minute.toString().padLeft(2, '0');
    return '$h:$m';
  }

  String? _formatDate(DateTime? d) {
    if (d == null) return '';
    return '${d.year}-${d.month.toString().padLeft(2, '0')}-${d.day.toString().padLeft(2, '0')}';
  }

  Future<void> _save() async {
    final title = _titleController.text.trim();
    if (title.isEmpty) {
      _snack('请输入标题');
      return;
    }
    if (_type == 'task' && _promptController.text.trim().isEmpty) {
      _snack('任务类型需要填写提示词');
      return;
    }

    setState(() => _saving = true);
    final ok = await context.read<ScheduleState>().saveSchedule(
      existing: widget.existing,
      title: title,
      type: _type,
      prompt: _promptController.text.trim(),
      time: _formatTime(_time),
      date: _formatDate(_date) ?? '',
      repeat: _repeat,
    );
    setState(() => _saving = false);
    if (!mounted) return;
    if (ok) {
      Navigator.pop(context);
    } else {
      _snack('保存失败，请检查网络与调度参数');
    }
  }

  Future<void> _delete() async {
    final id = widget.existing?.id;
    if (id == null) return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('删除调度'),
        content: const Text('确定要删除这条日程吗？'),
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
    final ok = await context.read<ScheduleState>().deleteSchedule(id);
    if (ok && mounted) Navigator.pop(context);
  }

  void _snack(String msg) {
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(msg)));
  }

  @override
  Widget build(BuildContext context) {
    final colorScheme = Theme.of(context).colorScheme;

    return Scaffold(
      appBar: AppBar(
        title: Text(_isEditing ? '编辑日程' : '新建日程'),
        actions: _isEditing
            ? [
                IconButton(
                  icon: const Icon(Icons.delete_outline, color: Colors.red),
                  onPressed: _delete,
                ),
              ]
            : null,
      ),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          Text('类型', style: TextStyle(fontWeight: FontWeight.w600, color: colorScheme.onSurface)),
          const SizedBox(height: 8),
          SegmentedButton<String>(
            segments: const [
              ButtonSegment(value: 'task', label: Text('任务'), icon: Icon(Icons.smart_toy_outlined)),
              ButtonSegment(value: 'reminder', label: Text('提醒'), icon: Icon(Icons.notifications_outlined)),
            ],
            selected: {_type},
            onSelectionChanged: (s) => setState(() => _type = s.first),
          ),
          const SizedBox(height: 20),
          TextField(
            controller: _titleController,
            decoration: const InputDecoration(labelText: '标题'),
          ),
          if (_type == 'task') ...[
            const SizedBox(height: 12),
            TextField(
              controller: _promptController,
              maxLines: 5,
              decoration: const InputDecoration(
                labelText: '任务提示词',
                hintText: '到点执行时发给 Agent 的内容',
              ),
            ),
          ],
          const SizedBox(height: 16),
          ListTile(
            contentPadding: EdgeInsets.zero,
            title: const Text('执行时间'),
            subtitle: Text(_formatTime(_time)),
            trailing: const Icon(Icons.schedule),
            onTap: () async {
              final picked = await showTimePicker(
                context: context,
                initialTime: _time,
              );
              if (picked != null) setState(() => _time = picked);
            },
          ),
          const SizedBox(height: 8),
          DropdownButtonFormField<String>(
            initialValue: _repeatOptions.any((o) => o.$1 == _repeat) ? _repeat : 'daily',
            decoration: const InputDecoration(labelText: '重复'),
            items: _repeatOptions
                .map((o) => DropdownMenuItem(value: o.$1, child: Text(o.$2)))
                .toList(),
            onChanged: (v) {
              if (v != null) setState(() => _repeat = v);
            },
          ),
          if (_repeat == 'once') ...[
            const SizedBox(height: 8),
            ListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('日期（可选）'),
              subtitle: Text(
                _date != null ? _formatDate(_date)! : '未选择则按今天计算',
              ),
              onTap: () async {
                final picked = await showDatePicker(
                  context: context,
                  initialDate: _date ?? DateTime.now(),
                  firstDate: DateTime.now(),
                  lastDate: DateTime.now().add(const Duration(days: 365 * 5)),
                );
                if (picked != null) setState(() => _date = picked);
              },
            ),
          ],
          const SizedBox(height: 24),
          SizedBox(
            width: double.infinity,
            height: 48,
            child: ElevatedButton(
              onPressed: _saving ? null : _save,
              child: _saving
                  ? const SizedBox(
                      width: 22,
                      height: 22,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : Text(_isEditing ? '保存' : '创建'),
            ),
          ),
        ],
      ),
    );
  }
}
