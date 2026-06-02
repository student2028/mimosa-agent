import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../models/user_schedule.dart';
import '../states/schedule_state.dart';
import 'schedule_editor_screen.dart';

/// Sidebar tab: user schedules (cron / timed agent tasks).
class SchedulesTab extends StatelessWidget {
  const SchedulesTab({super.key});

  @override
  Widget build(BuildContext context) {
    final colorScheme = Theme.of(context).colorScheme;

    return Consumer<ScheduleState>(
      builder: (context, scheduleState, _) {
        return RefreshIndicator(
          onRefresh: scheduleState.loadSchedules,
          child: ListView(
            padding: const EdgeInsets.all(16),
            children: [
              SizedBox(
                width: double.infinity,
                child: ElevatedButton.icon(
                  onPressed: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => const ScheduleEditorScreen(),
                    ),
                  ),
                  icon: const Icon(Icons.add),
                  label: const Text('新建日程'),
                ),
              ),
              const SizedBox(height: 16),
              if (scheduleState.isLoading)
                const Padding(
                  padding: EdgeInsets.all(32),
                  child: Center(child: CircularProgressIndicator()),
                )
              else if (scheduleState.schedules.isEmpty)
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 48),
                  child: Center(
                    child: Text(
                      '暂无日程\n点击上方按钮创建定时任务或提醒',
                      textAlign: TextAlign.center,
                      style: TextStyle(color: colorScheme.secondary, height: 1.5),
                    ),
                  ),
                )
              else
                ...scheduleState.schedules.map(
                  (s) => _ScheduleCard(schedule: s),
                ),
            ],
          ),
        );
      },
    );
  }
}

class _ScheduleCard extends StatelessWidget {
  final UserSchedule schedule;

  const _ScheduleCard({required this.schedule});

  @override
  Widget build(BuildContext context) {
    final colorScheme = Theme.of(context).colorScheme;
    final state = context.read<ScheduleState>();
    final isTask = schedule.type == 'task';
    final icon = isTask ? '🤖' : '🔔';
    final badge = isTask ? '任务' : '提醒';

    return Opacity(
      opacity: schedule.enabled ? 1 : 0.55,
      child: Container(
        margin: const EdgeInsets.only(bottom: 10),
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
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '$icon ${schedule.title.isNotEmpty ? schedule.title : "未命名"}',
                        style: TextStyle(
                          fontWeight: FontWeight.w600,
                          fontSize: 15,
                          color: colorScheme.onSurface,
                        ),
                      ),
                      const SizedBox(height: 6),
                      Wrap(
                        spacing: 6,
                        runSpacing: 4,
                        children: [
                          _chip(badge, isTask ? colorScheme.primary : Colors.orange),
                          Text(
                            schedule.metaLabel,
                            style: TextStyle(
                              fontSize: 12,
                              color: colorScheme.secondary,
                            ),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
                Switch(
                  value: schedule.enabled,
                  onChanged: (v) => state.setEnabled(schedule.id, v),
                ),
              ],
            ),
            const SizedBox(height: 10),
            Row(
              children: [
                TextButton(
                  onPressed: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => ScheduleEditorScreen(existing: schedule),
                    ),
                  ),
                  child: const Text('编辑'),
                ),
                TextButton(
                  onPressed: () async {
                    final ok = await state.runNow(schedule.id);
                    if (context.mounted) {
                      ScaffoldMessenger.of(context).showSnackBar(
                        SnackBar(
                          content: Text(ok ? '已触发执行' : '触发失败'),
                        ),
                      );
                    }
                  },
                  child: const Text('立即运行'),
                ),
                TextButton(
                  onPressed: () async {
                    final ok = await state.deleteSchedule(schedule.id);
                    if (context.mounted && !ok) {
                      ScaffoldMessenger.of(context).showSnackBar(
                        const SnackBar(content: Text('删除失败')),
                      );
                    }
                  },
                  child: const Text('删除', style: TextStyle(color: Colors.red)),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _chip(String label, Color color) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.1),
        borderRadius: BorderRadius.circular(8),
      ),
      child: Text(
        label,
        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: color),
      ),
    );
  }
}
