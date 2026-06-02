import 'package:flutter/widgets.dart';
import '../models/user_schedule.dart';
import '../services/api_service.dart';

class ScheduleState extends ChangeNotifier {
  final ApiService _api = ApiService();

  List<UserSchedule> schedules = [];
  bool isLoading = false;
  String? lastError;

  ScheduleState() {
    loadSchedules();
  }

  Future<void> loadSchedules() async {
    isLoading = true;
    lastError = null;
    notifyListeners();

    final raw = await _api.fetchSchedules();
    schedules = raw.map((m) => UserSchedule.fromJson(m)).toList()
      ..sort((a, b) => a.title.compareTo(b.title));

    isLoading = false;
    notifyListeners();
  }

  Future<bool> setEnabled(String scheduleId, bool enabled) async {
    final result = await _api.updateSchedule(scheduleId, {'enabled': enabled});
    if (result != null) {
      await loadSchedules();
      return true;
    }
    return false;
  }

  Future<bool> deleteSchedule(String scheduleId) async {
    final ok = await _api.deleteSchedule(scheduleId);
    if (ok) await loadSchedules();
    return ok;
  }

  Future<bool> runNow(String scheduleId) async {
    return _api.runScheduleNow(scheduleId);
  }

  Future<bool> saveSchedule({
    UserSchedule? existing,
    required String title,
    required String type,
    required String prompt,
    required String time,
    required String date,
    required String repeat,
    String scheduleKind = 'simple',
  }) async {
    final body = <String, dynamic>{
      'title': title,
      'type': type,
      'prompt': prompt,
      'schedule_kind': scheduleKind,
      'time': time,
      'date': date,
      'repeat': repeat,
    };

    final result = existing != null
        ? await _api.updateSchedule(existing.id, body)
        : await _api.createSchedule(body);

    if (result != null) {
      await loadSchedules();
      return true;
    }
    return false;
  }
}
