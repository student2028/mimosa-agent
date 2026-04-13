import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../services/api_service.dart';

class SettingsState extends ChangeNotifier {
  static const String defaultBackendUrl = 'http://127.0.0.1:8000';
  static const String defaultAuthToken = '';

  final ApiService _api = ApiService();

  String rules = '';
  String mcpConfig = '{"mcpServers": {}}';
  String backendUrl = defaultBackendUrl;
  String authToken = defaultAuthToken;
  String envContent = '';
  bool envExists = false;
  String envStatus = '';
  List<dynamic> skills = [];
  bool isFeishuChatActive = false;
  bool isLoaded = false;

  SettingsState() {
    _loadSettings();
  }

  Future<void> _loadSettings() async {
    final prefs = await SharedPreferences.getInstance();
    backendUrl = prefs.getString('mimosa:backend-url') ?? defaultBackendUrl;
    authToken = prefs.getString('mimosa:auth-token') ?? defaultAuthToken;
    envContent = prefs.getString('mimosa:env-content') ?? '';
    envExists = prefs.getBool('mimosa:env-exists') ?? false;
    envStatus = prefs.getString('mimosa:env-status') ?? '';

    // Load from server first; fall back to local cache
    try {
      final serverRules = await _api.fetchConfig();
      rules = serverRules.isNotEmpty
          ? serverRules
          : (prefs.getString('mimosa:rules') ?? '');
    } catch (_) {
      rules = prefs.getString('mimosa:rules') ?? '';
    }

    try {
      final serverMcp = await _api.fetchMcpConfig();
      if (serverMcp.isNotEmpty && serverMcp != '{"mcpServers": {}}') {
        mcpConfig = serverMcp;
      } else {
        mcpConfig =
            prefs.getString('mimosa:mcp-config') ?? '{"mcpServers": {}}';
      }
    } catch (_) {
      mcpConfig = prefs.getString('mimosa:mcp-config') ?? '{"mcpServers": {}}';
    }

    try {
      final env = await _api.fetchEnvConfig();
      if (env['ok'] == true) {
        envContent = env['content'] as String? ?? '';
        envExists = env['exists'] == true;
        envStatus = env['status'] as String? ?? envStatus;
      } else if (envStatus.isEmpty) {
        envStatus = env['status'] as String? ?? '加载 .env 失败';
      }
    } catch (_) {
      if (envStatus.isEmpty) {
        envStatus = '加载 .env 失败';
      }
    }

    await prefs.setString('mimosa:env-content', envContent);
    await prefs.setBool('mimosa:env-exists', envExists);
    await prefs.setString('mimosa:env-status', envStatus);

    isLoaded = true;
    notifyListeners();
  }

  /// Reload settings from server (useful when navigating to Settings screen)
  Future<void> reload() async {
    isLoaded = false;
    notifyListeners();
    await _loadSettings();
  }

  /// Save settings both locally (SharedPreferences) and to the server
  /// (/v1/config + /v1/mcp) so the agent actually picks them up.
  Future<bool> saveSettings(
    String newRules,
    String newMcpConfig,
    String newBackendUrl, {
    String? newAuthToken,
  }) async {
    rules = newRules;
    mcpConfig = newMcpConfig;
    backendUrl = newBackendUrl;
    if (newAuthToken != null) authToken = newAuthToken;

    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('mimosa:rules', rules);
    await prefs.setString('mimosa:mcp-config', mcpConfig);
    await prefs.setString('mimosa:backend-url', backendUrl);
    await prefs.setString('mimosa:auth-token', authToken);

    // Sync to server (matching webui's saveConfig)
    final rulesOk = await _api.saveConfig(rules);
    final mcpOk = await _api.saveMcpConfig(mcpConfig);

    notifyListeners();
    return rulesOk && mcpOk;
  }

  Future<String> reloadEnvConfig() async {
    final result = await _api.fetchEnvConfig();
    if (result['ok'] == true) {
      envContent = result['content'] as String? ?? '';
      envExists = result['exists'] == true;
    }
    envStatus = result['status'] as String? ?? '加载 .env 失败';

    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('mimosa:env-content', envContent);
    await prefs.setBool('mimosa:env-exists', envExists);
    await prefs.setString('mimosa:env-status', envStatus);

    notifyListeners();
    return envStatus;
  }

  Future<String> saveEnv(String newEnvContent) async {
    envContent = newEnvContent;

    final result = await _api.saveEnvConfig(newEnvContent);
    if (result['ok'] == true) {
      envExists = true;
    }
    envStatus = result['status'] as String? ?? '保存 .env 失败';

    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('mimosa:env-content', envContent);
    await prefs.setBool('mimosa:env-exists', envExists);
    await prefs.setString('mimosa:env-status', envStatus);

    notifyListeners();
    return envStatus;
  }

  void setFeishuChatActive(bool active) {
    isFeishuChatActive = active;
    notifyListeners();
  }
}
