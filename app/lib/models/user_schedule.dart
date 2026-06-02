class UserSchedule {
  final String id;
  final String type;
  final String title;
  final String prompt;
  final String time;
  final String date;
  final String repeat;
  final String scheduleKind;
  final String cronExpr;
  final double intervalS;
  final double runAt;
  final bool enabled;
  final double? nextRunAt;

  UserSchedule({
    required this.id,
    this.type = 'task',
    this.title = '',
    this.prompt = '',
    this.time = '09:00',
    this.date = '',
    this.repeat = 'daily',
    this.scheduleKind = 'simple',
    this.cronExpr = '',
    this.intervalS = 0,
    this.runAt = 0,
    this.enabled = true,
    this.nextRunAt,
  });

  factory UserSchedule.fromJson(Map<String, dynamic> json) {
    return UserSchedule(
      id: json['id'] as String? ?? '',
      type: json['type'] as String? ?? 'task',
      title: json['title'] as String? ?? '',
      prompt: json['prompt'] as String? ?? '',
      time: json['time'] as String? ?? '09:00',
      date: json['date'] as String? ?? '',
      repeat: json['repeat'] as String? ?? 'daily',
      scheduleKind: json['schedule_kind'] as String? ?? 'simple',
      cronExpr: json['cron_expr'] as String? ?? '',
      intervalS: (json['interval_s'] as num?)?.toDouble() ?? 0,
      runAt: (json['run_at'] as num?)?.toDouble() ?? 0,
      enabled: json['enabled'] as bool? ?? true,
      nextRunAt: (json['next_run_at'] as num?)?.toDouble() ??
          (json['next_run'] as num?)?.toDouble(),
    );
  }

  Map<String, dynamic> toJson() => {
    'title': title,
    'type': type,
    'prompt': prompt,
    'schedule_kind': scheduleKind,
    if (scheduleKind == 'simple') ...{
      'time': time,
      'date': date,
      'repeat': repeat,
    },
    if (scheduleKind == 'cron') 'cron_expr': cronExpr,
    if (scheduleKind == 'every') 'interval_s': intervalS.round(),
    if (scheduleKind == 'at') 'run_at': runAt.round(),
    'enabled': enabled,
  };

  String get metaLabel {
    switch (scheduleKind) {
      case 'cron':
        return cronExpr.isNotEmpty ? 'Cron: $cronExpr' : 'Cron';
      case 'every':
        if (intervalS >= 3600 && intervalS % 3600 == 0) {
          return '每 ${intervalS ~/ 3600} 小时';
        }
        if (intervalS >= 60) {
          return '每 ${(intervalS / 60).round()} 分钟';
        }
        return '每 ${intervalS.round()} 秒';
      case 'at':
        if (runAt <= 0) return '单次';
        final dt = DateTime.fromMillisecondsSinceEpoch(
          (runAt * 1000).round(),
        );
        return dt.toLocal().toString().substring(0, 16);
      default:
        final repeatLabel = switch (repeat) {
          'daily' => '每天',
          'weekdays' => '工作日',
          'weekly' => '每周',
          'once' => '一次',
          _ => repeat,
        };
        final datePart = date.isNotEmpty ? ' · $date' : '';
        return '$time · $repeatLabel$datePart';
    }
  }
}
