import 'dart:convert';
import 'package:flutter/widgets.dart';
import 'package:http/http.dart' as http;
import '../models/arena_model.dart';
import '../services/api_service.dart';

class ArenaState extends ChangeNotifier {
  final ApiService _api = ApiService();

  List<ArenaSession> arenas = [];
  ArenaSession? currentArena;
  bool isLoading = false;
  bool isOrchestrating = false;
  http.Client? _eventsClient;
  String? _userParticipantId;

  ArenaState() {
    loadArenas();
  }

  @override
  void dispose() {
    _eventsClient?.close();
    super.dispose();
  }

  String? get userParticipantId => _userParticipantId;

  Future<void> loadArenas() async {
    isLoading = true;
    notifyListeners();

    final rawList = await _api.fetchArenas();
    arenas = rawList
        .whereType<Map<String, dynamic>>()
        .map((m) => ArenaSession.fromJson(m))
        .toList();

    isLoading = false;
    notifyListeners();
  }

  Future<ArenaSession?> createArena({
    required String title,
    String goal = '',
    String policy = 'handoff',
    required List<Map<String, dynamic>> participants,
  }) async {
    try {
      final result = await _api.createArena(
        title: title,
        goal: goal,
        policy: policy,
        participants: participants,
      );
      if (result == null) {
        debugPrint('createArena: result is null');
        return null;
      }

      final arenaId = result['arena_id'] as String? ?? '';
      if (arenaId.isEmpty) {
        debugPrint(
          'createArena: arena_id is empty, keys=${result.keys.toList()}',
        );
        return null;
      }

      final arena = ArenaSession.fromJson(result);
      _extractUserParticipantId(result);

      arenas.insert(0, arena);
      currentArena = arena;
      notifyListeners();
      connectEvents(arenaId);
      return arena;
    } catch (e, stack) {
      debugPrint('createArena EXCEPTION: $e\n$stack');
      return null;
    }
  }

  /// Extract the user participant_id from arena API response.
  /// Server's Arena.to_dict() returns participants as a List.
  void _extractUserParticipantId(Map<String, dynamic> data) {
    final rawP = data['participants'];
    if (rawP is List) {
      for (final item in rawP) {
        if (item is Map<String, dynamic> && item['kind'] == 'user') {
          _userParticipantId = item['participant_id'] as String? ?? '';
          return;
        }
      }
    }
  }

  Future<void> openArena(String arenaId) async {
    // Always fetch full arena data (with participants)
    final data = await _api.getArena(arenaId);
    if (data != null) {
      final arena = ArenaSession.fromJson(data);
      _extractUserParticipantId(data);

      // Replace in list or insert
      final idx = arenas.indexWhere((a) => a.id == arenaId);
      if (idx >= 0) {
        arenas[idx] = arena;
      } else {
        arenas.insert(0, arena);
      }
      currentArena = arena;
      notifyListeners();
    }
    connectEvents(arenaId);
  }

  Future<void> sendMessage(
    String content, {
    String senderName = 'User',
    int autoTurns = 1,
  }) async {
    if (currentArena == null) return;
    final arenaId = currentArena!.id;

    if (_userParticipantId == null || _userParticipantId!.isEmpty) {
      final data = await _api.getArena(arenaId);
      if (data != null) _extractUserParticipantId(data);
      if (_userParticipantId == null || _userParticipantId!.isEmpty) {
        debugPrint('sendMessage: no user participant_id');
        return;
      }
    }

    // Add user message locally
    currentArena!.messages.add(
      ArenaMessage(
        participantId: _userParticipantId,
        speakerName: senderName,
        avatar: '👤',
        content: content,
        timestamp: DateTime.now().millisecondsSinceEpoch,
        kind: 'user',
      ),
    );
    isOrchestrating = true;
    notifyListeners();

    // Send to server — auto_orchestrate + turns handled server-side
    await _api.sendArenaMessage(
      arenaId,
      content,
      _userParticipantId!,
      turns: autoTurns,
    );

    // After sending, refresh arena to get generated messages
    // (server orchestrates and returns, SSE also pushes events)
    isOrchestrating = false;
    notifyListeners();
  }

  Future<void> conclude() async {
    if (currentArena == null) return;
    await _api.concludeArena(currentArena!.id);
    currentArena!.status = 'concluded';
    notifyListeners();
  }

  void connectEvents(String arenaId) async {
    _eventsClient?.close();
    _eventsClient = null;

    try {
      final (stream, client) = await _api.connectArenaEvents(arenaId);
      _eventsClient = client;

      await for (final line in stream) {
        if (line.startsWith('data: ')) {
          final dataStr = line.substring(6).trim();
          if (dataStr == '[DONE]') break;
          if (dataStr.startsWith(':')) continue; // keepalive comment
          try {
            _processEvent(dataStr);
          } catch (e) {
            debugPrint('Arena SSE parse error: $e');
          }
        }
      }
    } catch (e) {
      debugPrint('Arena SSE connection error: $e');
    } finally {
      isOrchestrating = false;
      notifyListeners();
    }
  }

  void _processEvent(String dataStr) {
    final data = jsonDecode(dataStr) as Map<String, dynamic>;
    // Server sends: data: {"room_event": {"event_id":..., "event_type":..., "payload":{...}}}
    final roomEvent =
        data['room_event'] as Map<String, dynamic>? ??
        data['arena_event'] as Map<String, dynamic>?;
    if (roomEvent == null) return;

    final eventType = roomEvent['event_type'] as String? ?? '';
    final payload = roomEvent['payload'] as Map<String, dynamic>? ?? {};
    final arena = currentArena;
    if (arena == null) return;

    switch (eventType) {
      case 'message.created':
        final msg = payload['message'] as Map<String, dynamic>?;
        if (msg != null) {
          final content = msg['content'] as String? ?? '';
          if (content.isEmpty) break;

          final pid = msg['participant_id'] as String? ?? '';
          if (pid == _userParticipantId) break; // don't duplicate user messages

          final isAgent = msg['kind'] != 'user';
          if (isAgent) {
            // Check if deltas already built this message
            final lastMsg = arena.messages.isNotEmpty
                ? arena.messages.last
                : null;
            if (lastMsg != null && lastMsg.participantId == pid) {
              // Replace delta content with final content
              lastMsg.content = content;
              notifyListeners();
              break;
            }
          }

          arena.messages.add(
            ArenaMessage(
              participantId: pid,
              speakerName: msg['participant_name'] as String? ?? 'Agent',
              avatar: _getParticipantAvatar(pid),
              content: content,
              timestamp: _parseTimestamp(msg['created_at']),
              kind: isAgent ? 'agent' : 'user',
            ),
          );
          notifyListeners();
        }
        break;

      case 'agent.turn.delta':
        final participant = payload['participant'] as Map<String, dynamic>?;
        final pid = participant?['participant_id'] as String? ?? '';
        final text = payload['text'] as String? ?? '';
        if (text.isEmpty || pid.isEmpty) break;

        final lastMsg = arena.messages.isNotEmpty ? arena.messages.last : null;
        if (lastMsg != null &&
            lastMsg.kind == 'agent' &&
            lastMsg.participantId == pid) {
          lastMsg.content += text;
        } else {
          arena.messages.add(
            ArenaMessage(
              participantId: pid,
              speakerName: participant?['name'] as String? ?? 'Agent',
              avatar: _getParticipantAvatar(pid),
              content: text,
              timestamp: DateTime.now().millisecondsSinceEpoch,
              kind: 'agent',
            ),
          );
        }
        isOrchestrating = true;
        notifyListeners();
        break;

      case 'agent.turn.completed':
        isOrchestrating = false;
        notifyListeners();
        break;

      case 'agent.turn.error':
        isOrchestrating = false;
        notifyListeners();
        break;

      case 'discussion.concluded':
        arena.status = 'concluded';
        isOrchestrating = false;
        notifyListeners();
        break;

      case 'discussion.reopened':
        arena.status = 'active';
        notifyListeners();
        break;
    }
  }

  String _getParticipantAvatar(String participantId) {
    if (currentArena == null) return '🤖';
    for (final p in currentArena!.participants) {
      if (p.participantId == participantId) {
        return p.avatar;
      }
    }
    return '🤖';
  }

  int _parseTimestamp(dynamic raw) {
    if (raw is num) {
      if (raw > 1e12) return raw.toInt();
      return (raw * 1000).toInt();
    }
    return DateTime.now().millisecondsSinceEpoch;
  }

  void disconnectEvents() {
    _eventsClient?.close();
    _eventsClient = null;
  }
}
