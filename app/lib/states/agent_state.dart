import 'package:flutter/widgets.dart';
import '../models/agent_profile.dart';
import '../services/api_service.dart';

class AgentState extends ChangeNotifier {
  final ApiService _api = ApiService();

  List<AgentProfile> profiles = [];
  bool isLoading = false;

  /// All registered tool names from the server
  List<String> availableTools = [];

  /// Tool name → group label mapping
  Map<String, List<String>> toolGroups = {};

  /// All discovered skills from the server (name, description, path, source)
  List<Map<String, dynamic>> availableSkills = [];

  AgentState() {
    loadProfiles();
    loadAvailableTools();
    loadAvailableSkills();
  }

  Future<void> loadProfiles() async {
    isLoading = true;
    notifyListeners();

    final rawList = await _api.fetchAgentProfiles();
    profiles = rawList
        .whereType<Map<String, dynamic>>()
        .map((m) => AgentProfile.fromJson(m))
        .toList();

    isLoading = false;
    notifyListeners();
  }

  Future<void> loadAvailableTools() async {
    final data = await _api.fetchAvailableTools();
    final rawTools = data['tools'] as List<dynamic>? ?? [];
    availableTools = rawTools.map((e) => e.toString()).toList();
    final rawGroups = data['groups'] as Map<String, dynamic>? ?? {};
    toolGroups = rawGroups.map(
      (k, v) =>
          MapEntry(k, (v as List<dynamic>).map((e) => e.toString()).toList()),
    );
    notifyListeners();
  }

  Future<void> loadAvailableSkills() async {
    availableSkills = await _api.fetchSkills();
    notifyListeners();
  }

  Future<bool> createProfile({
    required String name,
    String model = '',
    String avatar = '🤖',
    List<String> tags = const [],
    String rolePrompt = '',
    List<String> allowedTools = const [],
    List<String> skills = const [],
    String toolSet = '',
  }) async {
    final result = await _api.createAgentProfile(
      name: name,
      model: model,
      avatar: avatar,
      tags: tags,
      rolePrompt: rolePrompt,
      allowedTools: allowedTools,
      skills: skills,
      toolSet: toolSet,
    );
    if (result != null) {
      await loadProfiles();
      return true;
    }
    return false;
  }

  Future<bool> updateProfile(
    String agentId, {
    required String name,
    String model = '',
    String avatar = '🤖',
    List<String> tags = const [],
    String rolePrompt = '',
    List<String> allowedTools = const [],
    List<String> skills = const [],
    String toolSet = '',
  }) async {
    final result = await _api.updateAgentProfile(
      agentId,
      name: name,
      model: model,
      avatar: avatar,
      tags: tags,
      rolePrompt: rolePrompt,
      allowedTools: allowedTools,
      skills: skills,
      toolSet: toolSet,
    );
    if (result != null) {
      await loadProfiles();
      return true;
    }
    return false;
  }

  Future<bool> deleteProfile(String agentId) async {
    final ok = await _api.deleteAgentProfile(agentId);
    if (ok) {
      await loadProfiles();
    }
    return ok;
  }
}
