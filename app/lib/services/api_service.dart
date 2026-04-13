import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';

class ApiService {
  static const String defaultBackendUrl = 'http://127.0.0.1:8000';
  static const String defaultAuthToken = '';

  Future<String> _getBaseUrl() async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getString('mimosa:backend-url') ?? defaultBackendUrl;
  }

  Future<String> _getAuthToken() async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getString('mimosa:auth-token') ?? defaultAuthToken;
  }

  /// Build headers map with optional auth token + custom headers.
  Future<Map<String, String>> _headers([Map<String, String>? extra]) async {
    final token = await _getAuthToken();
    final h = <String, String>{};
    if (token.isNotEmpty) {
      h['Authorization'] = 'Bearer $token';
    }
    if (extra != null) h.addAll(extra);
    return h;
  }

  /// Expose headers for external clients like Dio
  Future<Map<String, String>> getAuthHeaders() async => await _headers();

  // ── Convenience wrappers that auto-inject auth ──

  Future<http.Response> _get(String url) async =>
      http.get(Uri.parse(url), headers: await _headers());

  Future<http.Response> _post(String url, {Object? body}) async => http.post(
    Uri.parse(url),
    headers: await _headers({'Content-Type': 'application/json'}),
    body: body is String ? body : jsonEncode(body),
  );

  Future<http.Response> _put(String url, {Object? body}) async => http.put(
    Uri.parse(url),
    headers: await _headers({'Content-Type': 'application/json'}),
    body: body is String ? body : jsonEncode(body),
  );

  Future<http.Response> _delete(String url) async =>
      http.delete(Uri.parse(url), headers: await _headers());

  // ─────────────────────────────────────────────

  Future<List<dynamic>> fetchModels() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/models');
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        return data['data'] ?? [];
      }
    } catch (e) {
      // Ignored intentionally for MVP
    }
    return [];
  }

  Future<List<dynamic>> fetchTools() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/tools');
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        return data['data'] ?? [];
      }
    } catch (e) {
      // Ignored intentionally
    }
    return [];
  }

  /// Sends a streaming chat request matching the webui protocol.
  Future<(Stream<String>, http.Client)> sendChatStream({
    required List<Map<String, dynamic>> messages,
    required String model,
    String? cascadeId,
    String? agentId,
    List<String>? allowedTools,
    String? systemPromptAppend,
    String? mode,
    String? workdir,
    bool? artifactsMode,
  }) async {
    final baseUrl = await _getBaseUrl();
    final authHeaders = await _headers();
    final client = http.Client();
    final request = http.Request(
      'POST',
      Uri.parse('$baseUrl/v1/chat/completions'),
    );
    request.headers['Content-Type'] = 'application/json';
    request.headers['Accept'] = 'text/event-stream';
    request.headers.addAll(authHeaders);

    final body = <String, dynamic>{
      'model': model,
      'messages': messages,
      'stream': true,
    };
    if (cascadeId != null && cascadeId.isNotEmpty) {
      body['cascade_id'] = cascadeId;
    }
    if (agentId != null && agentId.isNotEmpty) {
      body['agent_id'] = agentId;
    }
    if (allowedTools != null) {
      body['allowed_tools'] = allowedTools;
    }
    if (systemPromptAppend != null && systemPromptAppend.isNotEmpty) {
      body['system_prompt_append'] = systemPromptAppend;
    }
    if (mode != null && mode.isNotEmpty) {
      body['mode'] = mode;
    }
    if (workdir != null && workdir.isNotEmpty) {
      body['workdir'] = workdir;
    }
    if (artifactsMode != null) {
      body['artifacts_mode'] = artifactsMode;
    }
    request.body = jsonEncode(body);

    final response = await client.send(request);

    if (response.statusCode != 200) {
      client.close();
      throw Exception(
        'Failed to connect to streaming endpoint (HTTP ${response.statusCode})',
      );
    }

    final stream = response.stream
        .transform(utf8.decoder)
        .transform(const LineSplitter());

    return (stream, client);
  }

  Future<Map<String, dynamic>> fetchFeishuChats() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/api/feishu-chats');
      if (response.statusCode == 200) {
        return {'ok': true, 'data': jsonDecode(response.body)};
      }
    } catch (e) {
      // Ignored intentionally for MVP
    }
    return {'ok': false, 'data': []};
  }

  /// POST rules to /v1/config so the server-side agent picks them up.
  Future<bool> saveConfig(String rules) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post(
        '$baseUrl/v1/config',
        body: {'rules': rules},
      );
      return response.statusCode == 200;
    } catch (_) {
      return false;
    }
  }

  /// POST MCP config to /v1/mcp so the server registers tools.
  Future<bool> saveMcpConfig(String mcpJson) async {
    try {
      final baseUrl = await _getBaseUrl();
      final parsed = jsonDecode(mcpJson);
      final response = await _post('$baseUrl/v1/mcp', body: parsed);
      return response.statusCode == 200;
    } catch (_) {
      return false;
    }
  }

  /// GET /v1/config to load server-side rules.
  Future<String> fetchConfig() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/config');
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        return data['rules'] as String? ?? '';
      }
    } catch (_) {}
    return '';
  }

  /// GET /v1/mcp to load server-side MCP config.
  Future<String> fetchMcpConfig() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/mcp');
      if (response.statusCode == 200) {
        return response.body;
      }
    } catch (_) {}
    return '{"mcpServers": {}}';
  }

  /// GET /v1/env to load the raw .env content from the server.
  Future<Map<String, dynamic>> fetchEnvConfig() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/env');
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body) as Map<String, dynamic>;
        final exists = data['exists'] == true;
        return {
          'ok': true,
          'content': data['content'] as String? ?? '',
          'exists': exists,
          'status': exists ? '已从 .env 加载' : '.env 不存在，保存时会自动创建',
        };
      }
      return {
        'ok': false,
        'content': '',
        'exists': false,
        'status': '加载 .env 失败（HTTP ${response.statusCode}）',
      };
    } catch (_) {
      return {
        'ok': false,
        'content': '',
        'exists': false,
        'status': '加载 .env 失败',
      };
    }
  }

  /// POST /v1/env to save the raw .env content and trigger hot reload.
  Future<Map<String, dynamic>> saveEnvConfig(String content) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post(
        '$baseUrl/v1/env',
        body: {'content': content},
      );
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body) as Map<String, dynamic>;
        final activeProvider = data['active_provider'] as String? ?? '';
        final modelCount = data['model_count'];
        final providers = (data['providers'] as List<dynamic>? ?? [])
            .map((item) => item.toString())
            .join(', ');
        final summary = [
          if (activeProvider.isNotEmpty) '当前 Provider: $activeProvider',
          if (modelCount != null) '模型数: $modelCount',
          if (providers.isNotEmpty) '可用 Provider: $providers',
        ].join(' | ');
        return {
          'ok': true,
          'exists': true,
          'content': content,
          'status': summary.isEmpty ? '已保存并热重载' : '已保存并热重载 | $summary',
          ...data,
        };
      }
      return {
        'ok': false,
        'content': content,
        'exists': true,
        'status': '保存 .env 失败（HTTP ${response.statusCode}）',
      };
    } catch (_) {
      return {
        'ok': false,
        'content': content,
        'exists': true,
        'status': '保存 .env 失败',
      };
    }
  }

  /// GET /v1/voices - list available TTS voices.
  Future<List<Map<String, dynamic>>> fetchVoices() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/voices');
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        final voices = data['voices'] as List<dynamic>? ?? [];
        return voices.cast<Map<String, dynamic>>();
      }
    } catch (_) {}
    return [];
  }

  /// Fetch all active/persisted cascade sessions from the server.
  Future<List<Map<String, dynamic>>> fetchCascadeSessions() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/cascade/list');
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        final list = data['sessions'] as List<dynamic>? ?? [];
        return list.cast<Map<String, dynamic>>();
      }
    } catch (e) {
      debugPrint('[fetchCascadeSessions] error: $e');
    }
    return [];
  }

  /// Check cascade status.
  Future<Map<String, dynamic>?> getCascadeStatus(String cascadeId) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get(
        '$baseUrl/v1/cascade/${Uri.encodeComponent(cascadeId)}/status',
      );
      if (response.statusCode == 200) {
        return jsonDecode(response.body) as Map<String, dynamic>;
      }
      if (response.statusCode == 404) {
        return {'status': 'not_found'};
      }
      return {'status': 'error', 'httpStatus': response.statusCode};
    } catch (e) {
      debugPrint('[Resume] getCascadeStatus network error: $e');
      return null;
    }
  }

  /// Forcefully cancel a running cascade session on the server.
  Future<bool> cancelCascade(String cascadeId) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post(
        '$baseUrl/v1/cascade/${Uri.encodeComponent(cascadeId)}/cancel',
        body: {},
      );
      return response.statusCode == 200;
    } catch (e) {
      debugPrint('[Resume] cancelCascade network error: $e');
      return false;
    }
  }

  /// Interrupt the current step (e.g. long `run_command`) without tearing down the whole cascade.
  /// Matches webui: `POST /v1/cascade/{id}/cancel-step/{step_idx}`.
  Future<bool> cancelCascadeStep(String cascadeId, int stepIndex) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post(
        '$baseUrl/v1/cascade/${Uri.encodeComponent(cascadeId)}/cancel-step/$stepIndex',
        body: {},
      );
      if (response.statusCode != 200) return false;
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      return data['cancelled'] == true;
    } catch (e) {
      debugPrint('[cancelCascadeStep] network error: $e');
      return false;
    }
  }

  /// Resume a cascade SSE stream (replays buffered events + live).
  Future<(Stream<String>, http.Client)> resumeCascadeStream(
    String cascadeId,
  ) async {
    final baseUrl = await _getBaseUrl();
    final authHeaders = await _headers();
    final client = http.Client();
    final request = http.Request(
      'GET',
      Uri.parse('$baseUrl/v1/cascade/${Uri.encodeComponent(cascadeId)}/resume'),
    );
    request.headers['Accept'] = 'text/event-stream';
    request.headers.addAll(authHeaders);

    final response = await client.send(request);
    if (response.statusCode != 200) {
      client.close();
      throw Exception('Resume failed (HTTP ${response.statusCode})');
    }

    final stream = response.stream
        .transform(utf8.decoder)
        .transform(const LineSplitter());

    return (stream, client);
  }

  /// Fetch server-reconstructed chat messages for a cascade trajectory.
  Future<List<Map<String, dynamic>>> fetchCascadeMessages(
    String cascadeId,
  ) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get(
        '$baseUrl/v1/cascade/${Uri.encodeComponent(cascadeId)}/trajectory',
      );
      if (response.statusCode != 200) {
        return <Map<String, dynamic>>[];
      }
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      final rawMessages = data['messages'] as List<dynamic>? ?? <dynamic>[];
      return rawMessages
          .whereType<Map>()
          .map((item) => Map<String, dynamic>.from(item))
          .toList();
    } catch (e) {
      debugPrint('[fetchCascadeMessages] error: $e');
      return <Map<String, dynamic>>[];
    }
  }

  /// Build TTS URL for streaming audio playback.
  Future<String> getTtsUrl() async {
    final baseUrl = await _getBaseUrl();
    return '$baseUrl/v1/tts';
  }

  // ─── Agent Profiles ───

  Future<List<dynamic>> fetchAgentProfiles() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/agent-profiles');
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        return data['profiles'] as List<dynamic>? ?? [];
      }
    } catch (e) {
      debugPrint('fetchAgentProfiles error: $e');
    }
    return [];
  }

  Future<Map<String, dynamic>?> getAgentProfile(String agentId) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get(
        '$baseUrl/v1/agent-profiles/${Uri.encodeComponent(agentId)}',
      );
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        return data['profile'] as Map<String, dynamic>?;
      }
    } catch (e) {
      debugPrint('getAgentProfile error: $e');
    }
    return null;
  }

  Future<Map<String, dynamic>?> createAgentProfile({
    required String name,
    String model = '',
    String avatar = '🤖',
    List<String> tags = const [],
    String rolePrompt = '',
    List<String> allowedTools = const [],
    List<String> skills = const [],
  }) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post(
        '$baseUrl/v1/agent-profiles',
        body: {
          'name': name,
          'model': model,
          'avatar': avatar,
          'tags': tags,
          'role_prompt': rolePrompt,
          'allowed_tools': allowedTools,
          'skills': skills,
        },
      );
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        return data['profile'] as Map<String, dynamic>?;
      }
    } catch (e) {
      debugPrint('createAgentProfile error: $e');
    }
    return null;
  }

  Future<Map<String, dynamic>?> updateAgentProfile(
    String agentId, {
    required String name,
    String model = '',
    String avatar = '🤖',
    List<String> tags = const [],
    String rolePrompt = '',
    List<String> allowedTools = const [],
    List<String> skills = const [],
  }) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _put(
        '$baseUrl/v1/agent-profiles/${Uri.encodeComponent(agentId)}',
        body: {
          'name': name,
          'model': model,
          'avatar': avatar,
          'tags': tags,
          'role_prompt': rolePrompt,
          'allowed_tools': allowedTools,
          'skills': skills,
        },
      );
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        return data['profile'] as Map<String, dynamic>?;
      }
    } catch (e) {
      debugPrint('updateAgentProfile error: $e');
    }
    return null;
  }

  Future<bool> deleteAgentProfile(String agentId) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _delete(
        '$baseUrl/v1/agent-profiles/${Uri.encodeComponent(agentId)}',
      );
      return response.statusCode == 200;
    } catch (e) {
      debugPrint('deleteAgentProfile error: $e');
    }
    return false;
  }

  // ─── Available Tools (for profile editor) ───

  Future<Map<String, dynamic>> fetchAvailableTools() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/tools');
      if (response.statusCode == 200) {
        return jsonDecode(response.body) as Map<String, dynamic>;
      }
    } catch (e) {
      debugPrint('fetchAvailableTools error: $e');
    }
    return {'tools': <String>[], 'groups': <String, dynamic>{}};
  }

  // ─── Arenas (Group Chat) ───

  Future<List<dynamic>> fetchArenas() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/arenas');
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        return data['arenas'] as List<dynamic>? ?? [];
      }
    } catch (e) {
      debugPrint('fetchArenas error: $e');
    }
    return [];
  }

  Future<Map<String, dynamic>?> createArena({
    required String title,
    String goal = '',
    String policy = 'handoff',
    required List<Map<String, dynamic>> participants,
  }) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post(
        '$baseUrl/v1/arenas',
        body: {
          'title': title,
          'task_goal': goal,
          'orchestration_policy': policy,
          'participants': participants,
        },
      );
      debugPrint(
        'createArena status=${response.statusCode} body=${response.body.substring(0, response.body.length > 200 ? 200 : response.body.length)}',
      );
      if (response.statusCode == 200) {
        return jsonDecode(response.body) as Map<String, dynamic>?;
      }
    } catch (e) {
      debugPrint('createArena error: $e');
    }
    return null;
  }

  Future<Map<String, dynamic>?> getArena(String arenaId) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get(
        '$baseUrl/v1/arenas/${Uri.encodeComponent(arenaId)}',
      );
      if (response.statusCode == 200) {
        return jsonDecode(response.body) as Map<String, dynamic>?;
      }
    } catch (e) {
      debugPrint('getArena error: $e');
    }
    return null;
  }

  Future<bool> sendArenaMessage(
    String arenaId,
    String content,
    String participantId, {
    int turns = 1,
  }) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post(
        '$baseUrl/v1/arenas/${Uri.encodeComponent(arenaId)}/messages',
        body: {
          'content': content,
          'participant_id': participantId,
          'turns': turns,
        },
      );
      debugPrint('sendArenaMessage status=${response.statusCode}');
      return response.statusCode == 200;
    } catch (e) {
      debugPrint('sendArenaMessage error: $e');
    }
    return false;
  }

  Future<bool> orchestrateArena(String arenaId, {int turns = 1}) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post(
        '$baseUrl/v1/arenas/${Uri.encodeComponent(arenaId)}/orchestrate',
        body: {'turns': turns},
      );
      return response.statusCode == 200;
    } catch (e) {
      debugPrint('orchestrateArena error: $e');
    }
    return false;
  }

  Future<bool> concludeArena(String arenaId) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post(
        '$baseUrl/v1/arenas/${Uri.encodeComponent(arenaId)}/conclude',
        body: {},
      );
      return response.statusCode == 200;
    } catch (e) {
      debugPrint('concludeArena error: $e');
    }
    return false;
  }

  /// Connect to arena SSE events stream.
  Future<(Stream<String>, http.Client)> connectArenaEvents(
    String arenaId,
  ) async {
    final baseUrl = await _getBaseUrl();
    final authHeaders = await _headers();
    final client = http.Client();
    final request = http.Request(
      'GET',
      Uri.parse('$baseUrl/v1/arenas/${Uri.encodeComponent(arenaId)}/events'),
    );
    request.headers['Accept'] = 'text/event-stream';
    request.headers.addAll(authHeaders);

    final response = await client.send(request);
    if (response.statusCode != 200) {
      client.close();
      throw Exception('Arena events failed (HTTP ${response.statusCode})');
    }

    final stream = response.stream
        .transform(utf8.decoder)
        .transform(const LineSplitter());

    return (stream, client);
  }

  // ─── Skills ───

  Future<List<Map<String, dynamic>>> fetchSkills() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/skills');
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        if (data is List) {
          return data.cast<Map<String, dynamic>>();
        }
      }
    } catch (e) {
      debugPrint('fetchSkills error: $e');
    }
    return [];
  }

  // ─── Schedules ───

  Future<List<Map<String, dynamic>>> fetchSchedules() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/schedules');
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body);
        final list = data['schedules'] as List<dynamic>? ?? [];
        return list.cast<Map<String, dynamic>>();
      }
    } catch (e) {
      debugPrint('fetchSchedules error: $e');
    }
    return [];
  }

  Future<Map<String, dynamic>?> createSchedule(
    Map<String, dynamic> body,
  ) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post('$baseUrl/v1/schedules', body: body);
      if (response.statusCode == 200) {
        return jsonDecode(response.body) as Map<String, dynamic>;
      }
    } catch (e) {
      debugPrint('createSchedule error: $e');
    }
    return null;
  }

  Future<Map<String, dynamic>?> updateSchedule(
    String scheduleId,
    Map<String, dynamic> body,
  ) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _put(
        '$baseUrl/v1/schedules/${Uri.encodeComponent(scheduleId)}',
        body: body,
      );
      if (response.statusCode == 200) {
        return jsonDecode(response.body) as Map<String, dynamic>;
      }
    } catch (e) {
      debugPrint('updateSchedule error: $e');
    }
    return null;
  }

  Future<bool> deleteSchedule(String scheduleId) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _delete(
        '$baseUrl/v1/schedules/${Uri.encodeComponent(scheduleId)}',
      );
      return response.statusCode == 200;
    } catch (e) {
      debugPrint('deleteSchedule error: $e');
    }
    return false;
  }

  Future<bool> runSchedule(String scheduleId) async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _post(
        '$baseUrl/v1/schedules/${Uri.encodeComponent(scheduleId)}/run',
        body: {},
      );
      return response.statusCode == 200;
    } catch (e) {
      debugPrint('runSchedule error: $e');
    }
    return false;
  }

  // ─── App Updates ───

  /// GET /v1/app/check_update
  Future<Map<String, dynamic>?> checkAppUpdate() async {
    try {
      final baseUrl = await _getBaseUrl();
      final response = await _get('$baseUrl/v1/app/check_update');
      if (response.statusCode == 200) {
        return jsonDecode(response.body) as Map<String, dynamic>;
      }
    } catch (e) {
      debugPrint('checkAppUpdate error: $e');
    }
    return null;
  }

  Future<String> getAppDownloadUrl() async {
    final baseUrl = await _getBaseUrl();
    return '$baseUrl/v1/app/download';
  }

  /// GET /v1/browse-dir
  Future<Map<String, dynamic>?> browseDir([String path = '']) async {
    try {
      final baseUrl = await _getBaseUrl();
      final qs = path.isNotEmpty ? '?path=${Uri.encodeComponent(path)}' : '';
      final response = await _get('$baseUrl/v1/browse-dir$qs');
      if (response.statusCode == 200) {
        return jsonDecode(response.body) as Map<String, dynamic>;
      }
    } catch (e) {
      debugPrint('browseDir error: $e');
    }
    return null;
  }

  String _httpErrorMessage(http.Response response) {
    if (response.statusCode == 404) {
      return '接口不存在 (404)。请确认服务端已拉取最新代码并已执行 ./start.sh restart（需加载微信登录路由）。';
    }
    try {
      final m = jsonDecode(response.body) as Map<String, dynamic>?;
      final d = m?['detail'];
      if (d is String) {
        if (d == 'Not Found') {
          return '接口不存在。请重启 Cortex 服务端后再试。';
        }
        return d;
      }
      if (d is List && d.isNotEmpty) {
        final first = d.first;
        if (first is Map && first['msg'] != null)
          return first['msg'].toString();
        return first.toString();
      }
    } catch (_) {}
    return 'HTTP ${response.statusCode}';
  }

  /// POST /v1/channels/wechat/login-qr/start — session_id + login_url (+ qrcode_url alias)
  Future<Map<String, dynamic>> wechatLoginQrStart() async {
    final baseUrl = await _getBaseUrl();
    final response = await _post(
      '$baseUrl/v1/channels/wechat/login-qr/start',
      body: {},
    );
    if (response.statusCode != 200) {
      throw Exception(_httpErrorMessage(response));
    }
    return jsonDecode(response.body) as Map<String, dynamic>;
  }

  /// GET /v1/channels/wechat/login-qr/status?session_id=
  ///
  /// Server may block up to ~40s while upstream Weixin long-polls; use a long
  /// timeout and retries for transient mobile network / Tailscale blips.
  Future<Map<String, dynamic>> wechatLoginQrStatus(String sessionId) async {
    final baseUrl = await _getBaseUrl();
    final uri = Uri.parse(
      '$baseUrl/v1/channels/wechat/login-qr/status',
    ).replace(queryParameters: {'session_id': sessionId});
    const timeout = Duration(seconds: 90);
    for (var attempt = 0; attempt < 4; attempt++) {
      try {
        final h = await _headers();
        h['Connection'] = 'close';
        final response = await http.get(uri, headers: h).timeout(timeout);
        if (response.statusCode != 200) {
          throw Exception(_httpErrorMessage(response));
        }
        return jsonDecode(response.body) as Map<String, dynamic>;
      } catch (e) {
        final transient =
            e is SocketException ||
            e is TimeoutException ||
            e is http.ClientException ||
            e.toString().contains('SocketException');
        if (attempt < 3 && transient) {
          await Future<void>.delayed(
            Duration(milliseconds: 350 * (attempt + 1)),
          );
          continue;
        }
        rethrow;
      }
    }
    throw Exception('wechatLoginQrStatus failed');
  }

  /// POST /v1/create-dir
  Future<bool> createDir(String parent, String name) async {
    try {
      final baseUrl = await _getBaseUrl();
      final body = {'parent': parent, 'name': name};
      final response = await _post('$baseUrl/v1/create-dir', body: body);
      if (response.statusCode == 200) {
        final res = jsonDecode(response.body);
        return res['ok'] == true;
      }
      debugPrint('createDir failed: ${response.statusCode} ${response.body}');
    } catch (e) {
      debugPrint('createDir error: $e');
    }
    return false;
  }
}
