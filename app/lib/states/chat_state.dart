import 'package:flutter/widgets.dart';
import 'package:http/http.dart' as http;
import 'package:uuid/uuid.dart';
import 'dart:convert';
import 'dart:io';
import '../models/chat_model.dart';
import '../services/chat_storage.dart';
import '../services/api_service.dart';
import '../services/notification_service.dart';
import 'dart:async';

class ChatState extends ChangeNotifier with WidgetsBindingObserver {
  final ChatStorage _storage;
  final ApiService _api;
  final bool _idlePollingEnabled;

  List<ChatSession> chatHistory = [];
  List<dynamic> feishuChats = [];
  String? currentChatId;
  String selectedModel = '';
  List<dynamic> availableModels = [];
  List<dynamic> availableTools = [];
  bool isStreaming = false;
  String? _streamingChatId;
  http.Client? _activeClient;
  final Set<String> _streamingChatIds = <String>{};
  final Map<String, http.Client> _activeClientsByChat = <String, http.Client>{};
  Map<String, String> sessionStates = {};

  // Workdir and Artifacts Mode (matches webui logic)
  String? workdir;
  bool artifactsMode = false;

  void setWorkdir(String path) {
    workdir = path;
    notifyListeners();
  }

  void toggleArtifactsMode(bool enable) {
    artifactsMode = enable;
    notifyListeners();
  }

  Future<Map<String, dynamic>?> browseDir(String path) {
    return _api.browseDir(path);
  }

  /// Message queue: messages sent while another response is streaming are
  /// queued here and tagged with their originating chatId.
  final List<Map<String, dynamic>> _messageQueue = [];

  static String? _normalizeQueueChatId(dynamic raw) {
    if (raw == null) return null;
    return raw.toString();
  }

  List<int> _queuedMessageIndicesForChat(String? chatId) {
    if (chatId == null || chatId.isEmpty) {
      return const <int>[];
    }
    final indices = <int>[];
    for (var i = 0; i < _messageQueue.length; i++) {
      final entryId = _normalizeQueueChatId(_messageQueue[i]['chatId']);
      if (entryId != null && entryId == chatId) {
        indices.add(i);
      }
    }
    return indices;
  }

  List<Map<String, dynamic>> _queuedMessagesForChat(String? chatId) {
    return _queuedMessageIndicesForChat(
      chatId,
    ).map((index) => _messageQueue[index]).toList(growable: false);
  }

  int get pendingMessageCount =>
      _queuedMessageIndicesForChat(currentChatId).length;
  List<Map<String, dynamic>> get pendingMessages =>
      List.unmodifiable(_queuedMessagesForChat(currentChatId));

  void removeQueuedMessage(int index) {
    final queueIndices = _queuedMessageIndicesForChat(currentChatId);
    if (index >= 0 && index < queueIndices.length) {
      _messageQueue.removeAt(queueIndices[index]);
      notifyListeners();
    }
  }

  void reorderQueuedMessages(int oldIndex, int newIndex) {
    final queueIndices = _queuedMessageIndicesForChat(currentChatId);
    if (oldIndex < 0 || oldIndex >= queueIndices.length) return;
    if (newIndex > oldIndex) newIndex -= 1;
    if (newIndex < 0) newIndex = 0;

    final item = _messageQueue.removeAt(queueIndices[oldIndex]);
    final updatedIndices = _queuedMessageIndicesForChat(currentChatId);
    if (newIndex >= updatedIndices.length) {
      _messageQueue.add(item);
    } else {
      _messageQueue.insert(updatedIndices[newIndex], item);
    }
    notifyListeners();
  }

  /// Track cascade for background resume
  bool _wasStreamingBeforeBackground = false;
  String? _backgroundCascadeId;
  String? _backgroundChatId;
  bool _isInBackground = false;

  Timer? _idleTimer;

  /// During cascade SSE **replay** (resume), avoid notifying on every chunk — huge
  /// MCP/tool outputs can mean thousands of events and freeze the UI.
  bool _sseReplayBatching = false;
  Timer? _sseReplayNotifyTimer;

  void _cancelSseReplayThrottle() {
    _sseReplayNotifyTimer?.cancel();
    _sseReplayNotifyTimer = null;
  }

  /// Immediate notify while live-streaming; coalesced while replaying resume buffer.
  void _notifySseDelta() {
    if (_sseReplayBatching) {
      if (_sseReplayNotifyTimer != null) return;
      _sseReplayNotifyTimer = Timer(const Duration(milliseconds: 50), () {
        _sseReplayNotifyTimer = null;
        notifyListeners();
      });
    } else {
      notifyListeners();
    }
  }

  ChatSession? get currentChat => _findChatById(currentChatId);

  List<ChatMessageModel> get currentMessages => currentChat?.messages ?? [];

  ChatSession? _findChatById(String? chatId) {
    if (chatId == null || chatId.isEmpty) {
      return null;
    }
    return chatHistory.where((c) => c.id == chatId).firstOrNull;
  }

  bool _isChatStreaming(String? chatId) {
    if (chatId == null || chatId.isEmpty) return false;
    return _streamingChatIds.contains(chatId);
  }

  void _refreshStreamingSummary({String? preferredChatId}) {
    final preferred = preferredChatId;
    if (preferred != null && _streamingChatIds.contains(preferred)) {
      _streamingChatId = preferred;
    } else if (_streamingChatId != null &&
        _streamingChatIds.contains(_streamingChatId)) {
      // Keep the previously selected active chat if it is still streaming.
    } else if (_streamingChatIds.isNotEmpty) {
      _streamingChatId = _streamingChatIds.first;
    } else {
      _streamingChatId = null;
    }
    isStreaming = _streamingChatIds.isNotEmpty;
  }

  void _markChatStreaming(String chatId, {http.Client? client}) {
    _streamingChatIds.add(chatId);
    if (client != null) {
      _activeClientsByChat[chatId] = client;
    }
    _refreshStreamingSummary(
      preferredChatId: currentChatId == chatId ? chatId : _streamingChatId,
    );
  }

  void _clearChatStreaming(String chatId, {http.Client? client}) {
    if (client == null) {
      _activeClientsByChat.remove(chatId);
    } else {
      final tracked = _activeClientsByChat[chatId];
      if (tracked == null || identical(tracked, client)) {
        _activeClientsByChat.remove(chatId);
      }
    }
    _streamingChatIds.remove(chatId);
    _refreshStreamingSummary(preferredChatId: currentChatId);
  }

  ChatState({
    ChatStorage? storage,
    ApiService? api,
    bool autoInit = true,
    bool enableIdlePolling = true,
  }) : _storage = storage ?? ChatStorage(),
       _api = api ?? ApiService(),
       _idlePollingEnabled = enableIdlePolling {
    WidgetsBinding.instance.addObserver(this);
    if (autoInit) {
      _init();
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _stopIdlePolling();
    _cancelSseReplayThrottle();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused) {
      _onEnterBackground();
    } else if (state == AppLifecycleState.resumed) {
      _onReturnToForeground();
    }
  }

  void _onEnterBackground() {
    _isInBackground = true;
    final activeChatId = _isChatStreaming(currentChatId)
        ? currentChatId
        : streamingChatId;
    if (activeChatId != null) {
      final chat = _findChatById(activeChatId);
      debugPrint(
        '[BG] Enter background — streaming=$isStreaming, cascadeId=${chat?.cascadeId}, chatId=$activeChatId',
      );
      if (chat?.cascadeId != null) {
        _wasStreamingBeforeBackground = true;
        _backgroundCascadeId = chat!.cascadeId;
        _backgroundChatId = activeChatId;
        final client = _activeClientsByChat[activeChatId];
        client?.close();
        _activeClientsByChat.remove(activeChatId);
        if (identical(_activeClient, client)) {
          _activeClient = null;
        }
      } else {
        debugPrint('[BG] No cascadeId — resume will not be attempted');
      }
    } else {
      debugPrint('[BG] Enter background — not streaming');
    }
  }

  Future<void> _onReturnToForeground() async {
    _isInBackground = false;
    if (!_wasStreamingBeforeBackground || _backgroundCascadeId == null) {
      debugPrint(
        '[FG] Return foreground — no resume needed (wasStreaming=$_wasStreamingBeforeBackground, cascadeId=$_backgroundCascadeId)',
      );
      _wasStreamingBeforeBackground = false;
      return;
    }

    final cascadeId = _backgroundCascadeId!;
    final chatId = _backgroundChatId;
    _backgroundCascadeId = null;
    _backgroundChatId = null;

    debugPrint(
      '[FG] Return foreground — will resume cascade=$cascadeId, chat=$chatId',
    );

    // Wait for sendMessage's catch/finally to finish processing
    // the closed connection before we attempt resume.
    await Future.delayed(const Duration(milliseconds: 500));

    try {
      final chat = _findChatById(chatId);
      if (chat == null) {
        debugPrint('[FG] Chat $chatId not found in history');
        _cleanUpStreamingState(chatId);
        return;
      }

      final assistantMsg =
          chat.messages.isNotEmpty && chat.messages.last.role == 'assistant'
          ? chat.messages.last
          : null;
      if (assistantMsg == null) {
        debugPrint('[FG] No assistant message to resume');
        _cleanUpStreamingState(chatId);
        return;
      }

      // Backup existing content before any changes
      final backupContent = assistantMsg.content;
      final backupThoughts = List<String>.from(assistantMsg.thoughts);
      final backupSteps = List<dynamic>.from(assistantMsg.steps);

      final status = await _api.getCascadeStatus(cascadeId);
      final statusStr = status?['status'] as String? ?? 'unknown';
      debugPrint('[FG] Cascade status: $statusStr (raw=$status)');

      if (status == null) {
        // Network error — try resume anyway as a last resort
        debugPrint(
          '[FG] Status check failed (network) — attempting resume anyway',
        );
      } else if (statusStr == 'not_found') {
        // Session gone (server restarted?) — keep existing content
        debugPrint(
          '[FG] Session not found on server — keeping existing content',
        );
        _cleanUpStreamingState(chatId);
        _finalizeSteps(assistantMsg);
        await _storage.saveChats(chatHistory);
        notifyListeners();
        return;
      }

      // For running, completed, or network-error fallback — attempt resume
      if (statusStr == 'running' ||
          statusStr == 'completed' ||
          status == null) {
        assistantMsg.content = '';
        assistantMsg.thoughts.clear();
        assistantMsg.steps.clear();
        _markChatStreaming(chat.id);
        notifyListeners();

        try {
          debugPrint('[FG] Starting _resumeFromCascade...');
          await _resumeFromCascade(
            cascadeId,
            chat,
            assistantMsg,
            backupContent: backupContent,
            backupThoughts: backupThoughts,
            backupSteps: backupSteps,
          );
          debugPrint(
            '[FG] Resume completed successfully, content length=${assistantMsg.content.length}',
          );
        } catch (e) {
          debugPrint('[FG] Resume stream error: $e');
          if (assistantMsg.content.isEmpty &&
              _hasAssistantState(backupContent, backupThoughts, backupSteps)) {
            _restoreAssistantState(
              assistantMsg,
              backupContent,
              backupThoughts,
              backupSteps,
            );
            debugPrint(
              '[FG] Restored backup content (length=${backupContent.length})',
            );
          }
          _cleanUpStreamingState(chatId);
          _finalizeSteps(assistantMsg);
          await _storage.saveChats(chatHistory);
          notifyListeners();
        }
      } else {
        // Cascade idle or unknown — keep existing content
        debugPrint('[FG] Status=$statusStr — keeping existing content');
        _cleanUpStreamingState(chatId);
        _finalizeSteps(assistantMsg);
        await _storage.saveChats(chatHistory);
        notifyListeners();
      }
    } catch (e) {
      debugPrint('[FG] Resume from background failed: $e');
      _cleanUpStreamingState(chatId);
      notifyListeners();
    } finally {
      _wasStreamingBeforeBackground = false;
    }
  }

  void _cleanUpStreamingState([String? chatId]) {
    final targetChatId = chatId ?? _streamingChatId;
    if (targetChatId != null) {
      _clearChatStreaming(targetChatId);
    } else {
      _refreshStreamingSummary(preferredChatId: currentChatId);
    }
  }

  bool _isTransientStreamError(String errStr) {
    return errStr.contains('Connection closed') ||
        errStr.contains('Software caused connection abort') ||
        errStr.contains('SocketException');
  }

  void _restoreAssistantState(
    ChatMessageModel assistantMsg,
    String backupContent,
    List<String> backupThoughts,
    List<dynamic> backupSteps,
  ) {
    assistantMsg.content = backupContent;
    assistantMsg.thoughts
      ..clear()
      ..addAll(backupThoughts);
    assistantMsg.steps
      ..clear()
      ..addAll(backupSteps);
  }

  bool _hasAssistantState(
    String backupContent,
    List<String> backupThoughts,
    List<dynamic> backupSteps,
  ) {
    return backupContent.isNotEmpty ||
        backupThoughts.isNotEmpty ||
        backupSteps.isNotEmpty;
  }

  void _appendAssistantContentOnce(
    ChatMessageModel assistantMsg,
    String addition,
  ) {
    if (addition.isEmpty || assistantMsg.content.contains(addition)) {
      return;
    }
    assistantMsg.content = assistantMsg.content.isNotEmpty
        ? '${assistantMsg.content.trimRight()}\n\n$addition'
        : addition;
  }

  String? _normalizeRecoveredAttachment(dynamic rawAttachment) {
    if (rawAttachment is String && rawAttachment.startsWith('data:')) {
      return rawAttachment;
    }
    if (rawAttachment is Map) {
      final data = rawAttachment['data'];
      if (data is String && data.startsWith('data:')) {
        return data;
      }
    }
    return null;
  }

  List<ChatMessageModel> _deserializeRecoveredMessages(
    List<Map<String, dynamic>> rawMessages,
  ) {
    return rawMessages
        .map((raw) {
          final rawThoughts =
              raw['thoughts'] as List<dynamic>? ?? const <dynamic>[];
          final rawSteps = raw['steps'] as List<dynamic>? ?? const <dynamic>[];
          final rawAttachments =
              raw['attachments'] as List<dynamic>? ?? const <dynamic>[];
          final rawPendingOptions =
              raw['pendingOptions'] as List<dynamic>? ?? const <dynamic>[];

          return ChatMessageModel(
            role: raw['role'] as String? ?? 'assistant',
            content: raw['content'] as String? ?? '',
            thoughts: rawThoughts.whereType<String>().toList(growable: false),
            steps: rawSteps
                .map(
                  (step) => step is Map
                      ? Map<String, dynamic>.from(step)
                      : <String, dynamic>{},
                )
                .where((step) => step.isNotEmpty)
                .toList(growable: false),
            attachments: rawAttachments
                .map(_normalizeRecoveredAttachment)
                .whereType<String>()
                .toList(growable: false),
            pendingQuestion: raw['pendingQuestion'] as String?,
            pendingOptions: rawPendingOptions.whereType<String>().toList(
              growable: false,
            ),
            timestamp: (raw['timestamp'] as num?)?.toInt(),
          );
        })
        .toList(growable: false);
  }

  int _messageRichnessScore(ChatMessageModel message) {
    return message.content.length +
        message.thoughts.join('').length * 2 +
        message.steps.length * 200 +
        message.attachments.length * 100 +
        (message.pendingQuestion?.isNotEmpty == true ? 150 : 0) +
        message.pendingOptions.length * 25;
  }

  bool _shouldPreferRecoveredMessages(
    List<ChatMessageModel> existingMessages,
    List<ChatMessageModel> recoveredMessages,
  ) {
    if (recoveredMessages.isEmpty) return false;
    if (existingMessages.isEmpty) return true;
    if (recoveredMessages.length > existingMessages.length) return true;

    final existingRoles = existingMessages.map((msg) => msg.role).join('|');
    final recoveredRoles = recoveredMessages.map((msg) => msg.role).join('|');
    final existingScore = existingMessages.fold<int>(
      0,
      (sum, msg) => sum + _messageRichnessScore(msg),
    );
    final recoveredScore = recoveredMessages.fold<int>(
      0,
      (sum, msg) => sum + _messageRichnessScore(msg),
    );

    if (recoveredRoles != existingRoles && recoveredScore >= existingScore) {
      return true;
    }
    return recoveredScore > existingScore;
  }

  Future<bool> _hydrateChatFromCascade(
    ChatSession chat, {
    bool force = false,
  }) async {
    final cascadeId = chat.cascadeId;
    if (cascadeId == null || cascadeId.isEmpty) {
      return false;
    }
    if (_isChatStreaming(chat.id)) {
      return false;
    }

    try {
      final rawMessages = await _api.fetchCascadeMessages(cascadeId);
      final recoveredMessages = _deserializeRecoveredMessages(rawMessages);
      if (recoveredMessages.isEmpty) {
        return false;
      }

      if (!force &&
          !_shouldPreferRecoveredMessages(chat.messages, recoveredMessages)) {
        return false;
      }

      chat.messages = recoveredMessages
          .map((message) => ChatMessageModel.fromJson(message.toJson()))
          .toList();
      chat.updatedAt = DateTime.now().millisecondsSinceEpoch;
      await _storage.saveChats(chatHistory);
      notifyListeners();
      return true;
    } catch (e) {
      debugPrint('Hydrate chat from cascade error: $e');
      return false;
    }
  }

  bool get _shouldSanitizeGemmaFormatting {
    final model = selectedModel.trim().toLowerCase();
    return model.contains('gemma-4-31b-it') || model.contains('gemma-4-26b-it');
  }

  String _sanitizeGemmaFormattingArtifacts(String text) {
    if (!_shouldSanitizeGemmaFormatting || text.isEmpty) {
      return text;
    }

    var normalized = text;
    normalized = normalized.replaceAll(RegExp(r'\$\\(?:q|qq)uad\$'), '  ');
    normalized = normalized.replaceAll(RegExp(r'\\(?:q|qq)uad'), '  ');
    normalized = normalized.replaceAll(
      RegExp(r'\$\\(?:right|Right)arrow\$'),
      '→',
    );
    normalized = normalized.replaceAll(RegExp(r'\\(?:right|Right)arrow'), '→');
    normalized = normalized.replaceAll(RegExp(r' {3,}'), '  ');
    return normalized;
  }

  Future<void> _resumeFromCascade(
    String cascadeId,
    ChatSession chat,
    ChatMessageModel assistantMsg, {
    String backupContent = '',
    List<String> backupThoughts = const <String>[],
    List<dynamic> backupSteps = const <dynamic>[],
  }) async {
    http.Client? client;
    var shouldFinalizeSteps = true;
    var shouldProcessQueue = true;
    var shouldSyncRenderedTurnCount = true;
    try {
      _sseReplayBatching = true;
      final (stream, httpClient) = await _api.resumeCascadeStream(cascadeId);
      client = httpClient;
      _activeClientsByChat[chat.id] = client;
      _activeClient = client;

      await for (final line in stream) {
        if (line.startsWith('data: ')) {
          final dataStr = line.substring(6).trim();
          if (dataStr == '[DONE]') break;
          try {
            _processSSEData(dataStr, assistantMsg, chat);
          } catch (e) {
            debugPrint('Parse SSE line error: $e');
          }
        }
      }
    } catch (e) {
      final errStr = e.toString();
      // Only treat as user cancel when cancelStream set _cancelledChats (not !isStreaming —
      // that mislabels network drops and races as "已取消").
      final userPressedCancel = _cancelledChats[chat.id] == true;
      if (userPressedCancel) {
        if (!assistantMsg.content.endsWith('⏹ 已取消')) {
          _appendAssistantContentOnce(assistantMsg, '⏹ 已取消');
        }
      } else if (_isTransientStreamError(errStr)) {
        shouldFinalizeSteps = false;
        shouldProcessQueue = false;
        shouldSyncRenderedTurnCount = false;
        if (assistantMsg.content.isEmpty &&
            _hasAssistantState(backupContent, backupThoughts, backupSteps)) {
          _restoreAssistantState(
            assistantMsg,
            backupContent,
            backupThoughts,
            backupSteps,
          );
        }
      } else {
        _appendAssistantContentOnce(assistantMsg, '**重连失败:** $errStr');
      }
    } finally {
      _cancelSseReplayThrottle();
      _sseReplayBatching = false;
      client?.close();
      if (_activeClient == client) {
        _activeClient = null;
      }
      _clearChatStreaming(chat.id, client: client);
      if (shouldFinalizeSteps) {
        _finalizeSteps(assistantMsg);
      }
      chat.updatedAt = DateTime.now().millisecondsSinceEpoch;
      await _storage.saveChats(chatHistory);
      _notifyIfInBackground(chat);
      notifyListeners();
      if (shouldSyncRenderedTurnCount && chat.cascadeId != null) {
        await _syncRenderedTurnCount(chat.cascadeId!);
      }
      if (shouldProcessQueue) {
        unawaited(_processQueueForChat(chat.id));
      }
    }
  }

  Future<void> _syncRenderedTurnCount(String cascadeId) async {
    try {
      final st = await _api.getCascadeStatus(cascadeId);
      if (st != null) {
        if (currentChat?.cascadeId != cascadeId) return;
        final fetchedTurnCount = (st['turnCount'] as num?)?.toInt() ?? 0;
        if (fetchedTurnCount >= _renderedTurnCount) {
          _renderedTurnCount = fetchedTurnCount;
        }
      }
    } catch (e) {
      debugPrint('Sync rendered turn count error: $e');
    }
  }

  bool _shouldAttachDuringIdlePoll({
    required String? status,
    required int turnCount,
    required int chunkCount,
    required int renderedTurnCount,
  }) {
    if (status == 'completed') {
      return turnCount > renderedTurnCount && chunkCount > 0;
    }
    if (status != 'running') {
      return false;
    }
    if (turnCount > renderedTurnCount) {
      return true;
    }
    return renderedTurnCount == 0 && chunkCount > 0;
  }

  @visibleForTesting
  bool shouldAttachDuringIdlePollForTesting({
    required String? status,
    required int turnCount,
    required int chunkCount,
    required int renderedTurnCount,
  }) {
    return _shouldAttachDuringIdlePoll(
      status: status,
      turnCount: turnCount,
      chunkCount: chunkCount,
      renderedTurnCount: renderedTurnCount,
    );
  }

  Future<void> _init() async {
    chatHistory = await _storage.loadChats();
    if (chatHistory.isNotEmpty) {
      currentChatId = chatHistory.first.id;
    }
    await Future.wait([fetchModels(), fetchFeishuChats(), fetchTools()]);

    // Fetch default workdir on boot
    try {
      final res = await _api.browseDir();
      if (res != null && workdir == null) {
        workdir = res['current']?.toString();
      }
    } catch (_) {}

    final initialChat = currentChat;
    if (initialChat?.cascadeId != null) {
      await _hydrateChatFromCascade(initialChat!);
    }

    _startIdlePolling();
    notifyListeners();
  }

  Future<void> fetchFeishuChats() async {
    final result = await _api.fetchFeishuChats();
    if (result['ok'] == true) {
      feishuChats = result['data'] ?? [];
    }
    notifyListeners();
  }

  Future<void> fetchModels() async {
    availableModels = await _api.fetchModels();
    if (availableModels.isNotEmpty && selectedModel.isEmpty) {
      selectedModel =
          availableModels.first['id'] ??
          availableModels.first['model_uid'] ??
          '';
    }
    notifyListeners();
  }

  Future<void> fetchTools() async {
    availableTools = await _api.fetchTools();
    notifyListeners();
  }

  void selectModel(String modelId) {
    selectedModel = modelId;
    notifyListeners();
  }

  static const Set<String> _cascadeModes = {
    'ask',
    'plan',
    'verify',
    'code',
    'bughunter',
  };

  String _normalizeCascadeMode(String? raw) {
    final s = (raw ?? 'code').toLowerCase();
    return _cascadeModes.contains(s) ? s : 'code';
  }

  void selectCascadeMode(String mode) {
    final chat = currentChat;
    if (chat == null) return;
    chat.cascadeMode = _normalizeCascadeMode(mode);
    _storage.saveChats(chatHistory);
    notifyListeners();
  }

  Future<void> createNewChat({
    String? agentId,
    List<String>? allowedTools,
  }) async {
    final id = const Uuid().v4();
    final newChat = ChatSession(
      id: id,
      title: 'New chat',
      messages: [],
      agentId: agentId,
      allowedTools: allowedTools,
      createdAt: DateTime.now().millisecondsSinceEpoch,
      updatedAt: DateTime.now().millisecondsSinceEpoch,
    );
    chatHistory.insert(0, newChat);
    currentChatId = id;
    _renderedTurnCount = 0;
    _startIdlePolling();
    // Rebuild immediately so composer/list use the new currentChatId before
    // storage I/O; otherwise queue/hints can show the previous session briefly.
    notifyListeners();
    await _storage.saveChats(chatHistory);
    notifyListeners();
  }

  Future<void> switchToChat(String id) async {
    currentChatId = id;
    _renderedTurnCount = 0;
    _startIdlePolling();
    // Same as createNewChat: avoid stale UI while cascade sync runs.
    notifyListeners();
    final chat = currentChat;
    if (chat?.cascadeId != null) {
      await _syncRenderedTurnCount(chat!.cascadeId!);
      await _hydrateChatFromCascade(chat);
    }
    notifyListeners();
  }

  Future<void> deleteChat(String id) async {
    final deletedChat = _findChatById(id);
    if (_isChatStreaming(id)) {
      await _cancelStreamingChat(deletedChat);
    }
    _messageQueue.removeWhere(
      (entry) => _normalizeQueueChatId(entry['chatId']) == id,
    );

    chatHistory.removeWhere((c) => c.id == id);
    if (currentChatId == id) {
      currentChatId = chatHistory.isNotEmpty ? chatHistory.first.id : null;
      _renderedTurnCount = 0;
      _startIdlePolling();
    }
    notifyListeners();
    await _storage.saveChats(chatHistory);
    notifyListeners();
  }

  /// Build the messages array matching the webui protocol:
  /// all user + assistant turns (excluding the empty placeholder).
  /// For user messages with attachments, uses OpenAI Vision multipart content format.
  /// For voice messages, uses audio multipart format for server-side ASR.
  List<Map<String, dynamic>> _buildMessagesPayload(ChatSession chat) {
    final result = <Map<String, dynamic>>[];
    for (final msg in chat.messages) {
      if (msg.role == 'assistant' && msg.content.isEmpty) continue;
      if (msg.role == 'user' && msg.isVoice && msg.attachments.isNotEmpty) {
        // Voice message: send audio data URI for server-side ASR
        final parts = <Map<String, dynamic>>[
          {
            'type': 'audio',
            'audio': {
              'url': msg.attachments.first,
              'duration': msg.voiceDurationSecs,
            },
          },
        ];
        result.add({'role': msg.role, 'content': parts});
      } else if (msg.role == 'user' && msg.attachments.isNotEmpty) {
        // OpenAI Vision format: content is an array of parts
        final parts = <Map<String, dynamic>>[];
        if (msg.content.isNotEmpty) {
          parts.add({'type': 'text', 'text': msg.content});
        }
        for (final dataUri in msg.attachments) {
          parts.add({
            'type': 'image_url',
            'image_url': {'url': dataUri},
          });
        }
        result.add({'role': msg.role, 'content': parts});
      } else {
        result.add({'role': msg.role, 'content': msg.content});
      }
    }
    return result;
  }

  Future<void> _cancelStreamingChat(ChatSession? chat) async {
    final cascadeId = chat?.cascadeId;
    if (chat != null && cascadeId != null) {
      // Set immediately so stream catch can tell user-initiated cancel from network
      // (do not wait for HTTP cancel to finish).
      _cancelledChats[chat.id] = true;
      _cancellingChats[chat.id] = true;
      // Chat list tab reads sessionStates; update immediately so the spinner stops
      // without waiting for the 3s poll (or stale running/busy from the last fetch).
      sessionStates = Map<String, String>.from(sessionStates)
        ..[cascadeId] = 'idle';
      notifyListeners();
      try {
        await _api.cancelCascade(cascadeId).timeout(const Duration(seconds: 2));
      } catch (e) {
        debugPrint('Cancel api timed out or failed: $e');
      } finally {
        _cancellingChats.remove(chat.id);
      }
      await _refreshSessionStatesFromServer();
      _reapplyCancelledSessionOverrides();
    }

    final chatId = chat?.id;
    if (chatId != null) {
      final client = _activeClientsByChat.remove(chatId);
      client?.close();
      if (identical(_activeClient, client)) {
        _activeClient = null;
      }
      _clearChatStreaming(chatId);

      // Post-cancellation cleanup: now perfectly safe to process the queue
      // without hitting the "cancel killed the new task" backend race-condition.
      unawaited(_processQueueForChat(chatId));
    }
    notifyListeners();
  }

  /// Cancel the current streaming response and stop the backend agent.
  Future<void> cancelStream() async {
    final chat = _isChatStreaming(currentChatId)
        ? currentChat
        : _findChatById(streamingChatId);
    await _cancelStreamingChat(chat);
  }

  /// Interrupt only the current tool step (e.g. long `run_command`), same as webui cancel-step.
  Future<bool> cancelCascadeStep(int stepIndex) async {
    final cid = currentChat?.cascadeId;
    if (cid == null) return false;
    return _api.cancelCascadeStep(cid, stepIndex);
  }

  /// Whether the CURRENT chat is streaming
  bool get isCurrentChatStreaming => _isChatStreaming(currentChatId);
  bool get hasActiveStreaming => _streamingChatIds.isNotEmpty;
  bool get isOtherChatStreaming =>
      _streamingChatIds.any((chatId) => chatId != currentChatId);

  String? get streamingChatId {
    if (_isChatStreaming(currentChatId)) {
      return currentChatId;
    }
    if (_streamingChatId != null && _isChatStreaming(_streamingChatId)) {
      return _streamingChatId;
    }
    return _streamingChatIds.isEmpty ? null : _streamingChatIds.first;
  }

  ChatSession? get streamingChat => _findChatById(streamingChatId);

  final Map<String, bool> _cancelledChats = {};
  final Map<String, bool> _cancellingChats = {};

  Future<void> sendMessage(
    String text, {
    List<String> attachments = const [],
    String? overrideCascadeMode,
  }) async {
    if (text.trim().isEmpty && attachments.isEmpty) return;

    if (currentChatId == null) {
      await createNewChat();
    }
    final chatId = currentChatId;
    if (chatId == null) return;

    // Clear the cancellation suppression since this is a new intentional turn
    _cancelledChats.remove(chatId);

    // Only one active stream is supported; queue any new send against the
    // chat it originated from so it can be replayed in the correct session.
    if (_isChatStreaming(chatId)) {
      final qChat = _findChatById(chatId);
      _messageQueue.add({
        'text': text,
        'attachments': List<String>.from(attachments),
        'chatId': chatId,
        if (qChat != null) 'cascadeMode': qChat.cascadeMode,
      });
      notifyListeners();
      return;
    }

    await _sendMessageToChat(
      chatId,
      text,
      attachments: attachments,
      overrideCascadeMode: overrideCascadeMode,
    );
  }

  /// Send a voice message: audio file → base64 → server-side ASR → agent.
  Future<void> sendVoiceMessage({
    required String audioFilePath,
    required double durationSecs,
  }) async {
    if (currentChatId == null) {
      await createNewChat();
    }
    final chatId = currentChatId;
    if (chatId == null) return;

    // Read audio file and convert to base64 data URI
    final file = File(audioFilePath);
    if (!await file.exists()) {
      debugPrint('[Voice] Audio file not found: $audioFilePath');
      return;
    }
    final bytes = await file.readAsBytes();
    final b64 = base64Encode(bytes);
    final ext = audioFilePath.split('.').last.toLowerCase();
    final mime = ext == 'wav'
        ? 'audio/wav'
        : ext == 'mp4' || ext == 'm4a'
        ? 'audio/mp4'
        : ext == 'ogg'
        ? 'audio/ogg'
        : 'audio/webm';
    final dataUri = 'data:$mime;base64,$b64';

    _cancelledChats.remove(chatId);

    final chat = _findChatById(chatId);
    if (chat == null) return;

    if (chat.title == 'New chat') {
      chat.title = '🎤 语音消息';
    }

    // Queue if already streaming
    if (_isChatStreaming(chatId)) {
      _messageQueue.add({
        'text': '🎤 语音消息',
        'attachments': <String>[dataUri],
        'chatId': chatId,
        'isVoice': true,
        'voiceDurationSecs': durationSecs,
        'audioFilePath': audioFilePath,
        if (chat.cascadeMode.isNotEmpty) 'cascadeMode': chat.cascadeMode,
      });
      notifyListeners();
      return;
    }

    // Delegate to the shared streaming method
    await _sendMessageToChat(
      chatId,
      '🎤 语音消息',
      attachments: [dataUri],
      isVoice: true,
      voiceDurationSecs: durationSecs,
      audioFilePath: audioFilePath,
    );
  }

  Future<void> _sendMessageToChat(
    String chatId,
    String text, {
    List<String> attachments = const [],
    String? overrideCascadeMode,
    bool isVoice = false,
    double voiceDurationSecs = 0,
    String? audioFilePath,
  }) async {
    final chat = _findChatById(chatId);
    if (chat == null) return;

    final displayText = text.isNotEmpty
        ? text
        : (attachments.isNotEmpty ? '[Image]' : '');
    if (chat.title == 'New chat') {
      chat.title = displayText.length > 20
          ? '${displayText.substring(0, 20)}...'
          : displayText;
    }

    chat.messages.add(
      ChatMessageModel(
        role: 'user',
        content: text,
        attachments: List<String>.from(attachments),
        isVoice: isVoice,
        voiceDurationSecs: voiceDurationSecs,
        audioFilePath: audioFilePath,
      ),
    );

    final assistantMsg = ChatMessageModel(role: 'assistant', content: '');
    chat.messages.add(assistantMsg);

    _markChatStreaming(chatId);
    notifyListeners();

    http.Client? client;
    try {
      final messages = _buildMessagesPayload(chat);
      final modeForRequest = _normalizeCascadeMode(
        overrideCascadeMode ?? chat.cascadeMode,
      );
      final (stream, httpClient) = await _api.sendChatStream(
        messages: messages,
        model: selectedModel,
        cascadeId: chat.cascadeId,
        agentId: chat.agentId,
        allowedTools: chat.allowedTools,
        mode: modeForRequest,
        workdir: workdir,
        artifactsMode: artifactsMode,
      );
      client = httpClient;
      _activeClientsByChat[chatId] = client;
      _activeClient = client;

      await for (final line in stream) {
        if (line.startsWith('data: ')) {
          final dataStr = line.substring(6).trim();
          if (dataStr == '[DONE]') break;
          try {
            _processSSEData(dataStr, assistantMsg, chat);
          } catch (e) {
            debugPrint('Parse SSE line error: $e');
          }
        }
      }
    } catch (e) {
      if (!_wasStreamingBeforeBackground) {
        final errStr = e.toString();
        final userPressedCancel = _cancelledChats[chat.id] == true;
        if (userPressedCancel) {
          if (!assistantMsg.content.endsWith('⏹ 已取消')) {
            if (assistantMsg.content.isNotEmpty) {
              assistantMsg.content =
                  '${assistantMsg.content.trimRight()}\n\n⏹ 已取消';
            } else {
              assistantMsg.content = '⏹ 已取消';
            }
          }
        } else if (errStr.contains('Connection closed') ||
            errStr.contains('Software caused connection abort') ||
            errStr.contains('SocketException')) {
          assistantMsg.content += '\n\n**连接中断:** $errStr';
        } else {
          assistantMsg.content += '\n\n**网络异常:** $errStr';
        }
      }
    } finally {
      client?.close();
      if (_activeClient == client) {
        _activeClient = null;
      }
      if (_wasStreamingBeforeBackground) {
        // Background transition — _onReturnToForeground will resume.
      } else {
        _clearChatStreaming(chatId, client: client);
        _finalizeSteps(assistantMsg);
        chat.updatedAt = DateTime.now().millisecondsSinceEpoch;
        await _storage.saveChats(chatHistory);
        _notifyIfInBackground(chat);
        notifyListeners();
        if (chat.cascadeId != null) {
          await _syncRenderedTurnCount(chat.cascadeId!);
        }
        unawaited(_processQueueForChat(chatId));
      }
    }
  }

  void _processSSEData(
    String dataStr,
    ChatMessageModel assistantMsg,
    ChatSession chat,
  ) {
    final data = jsonDecode(dataStr);

    final cid = data['cascade_id'] as String?;
    if (cid != null && cid.isNotEmpty) {
      chat.cascadeId = cid;
    }

    final choices = data['choices'] as List<dynamic>?;
    if (choices != null && choices.isNotEmpty) {
      final delta = choices[0]['delta'] as Map<String, dynamic>?;
      if (delta != null) {
        final content = delta['content'] as String?;
        if (content != null && content.isNotEmpty) {
          assistantMsg.content += content;
          assistantMsg.content = _sanitizeGemmaFormattingArtifacts(
            assistantMsg.content,
          );
          _notifySseDelta();
        }

        final replaceContent = delta['replace_content'] as String?;
        if (replaceContent != null && replaceContent.isNotEmpty) {
          assistantMsg.content = _sanitizeGemmaFormattingArtifacts(
            replaceContent,
          );
          _notifySseDelta();
        }

        final thought = delta['thought'] as String?;
        if (thought != null && thought.isNotEmpty) {
          assistantMsg.thoughts.add(thought);
          _notifySseDelta();
        }

        final toolCall = delta['tool_call'];
        if (toolCall is Map<String, dynamic>) {
          final stepKey =
              '${toolCall['kind'] ?? 'step'}:${toolCall['stepIndex'] ?? ''}:${toolCall['toolType'] ?? ''}';
          final existingIdx = _findStepIndexByKey(assistantMsg.steps, stepKey);
          if (existingIdx >= 0) {
            final existing = Map<String, dynamic>.from(
              assistantMsg.steps[existingIdx] as Map<String, dynamic>,
            );
            existing.addAll(toolCall);
            assistantMsg.steps[existingIdx] = existing;
          } else {
            assistantMsg.steps.add(Map<String, dynamic>.from(toolCall));
          }

          // Detect ask_user_question interactive state
          if (toolCall['awaitingAnswer'] == true &&
              toolCall['question'] is String) {
            assistantMsg.pendingQuestion = toolCall['question'] as String;
            final rawOptions = toolCall['options'];
            if (rawOptions is List) {
              assistantMsg.pendingOptions = rawOptions
                  .map((o) => o.toString())
                  .toList();
            }
          }

          _notifySseDelta();
        }
      }
    }
  }

  /// Prefer scanning from the end — streaming updates usually touch the latest step.
  static int _findStepIndexByKey(List<dynamic> steps, String stepKey) {
    for (int i = steps.length - 1; i >= 0; i--) {
      final s = steps[i];
      if (s is Map<String, dynamic>) {
        final k =
            '${s['kind'] ?? 'step'}:${s['stepIndex'] ?? ''}:${s['toolType'] ?? ''}';
        if (k == stepKey) return i;
      }
    }
    return -1;
  }

  void _notifyIfInBackground(ChatSession chat) {
    if (_isInBackground) {
      final preview = chat.title.isNotEmpty && chat.title != 'New chat'
          ? chat.title
          : 'Mimosa';
      NotificationService.instance.showTaskComplete(
        title: 'Mimosa',
        body: '$preview — 任务已完成，点击查看',
      );
    }
  }

  void _finalizeSteps(ChatMessageModel assistantMsg) {
    for (int i = 0; i < assistantMsg.steps.length; i++) {
      final s = assistantMsg.steps[i];
      if (s is Map<String, dynamic>) {
        final status = s['status'];
        if (status == null ||
            status == 1 ||
            status == 'running' ||
            status == 'pending') {
          final updated = Map<String, dynamic>.from(s);
          updated['status'] = 3;
          assistantMsg.steps[i] = updated;
        }
      }
    }
  }

  /// Answer an interactive question posed by the agent
  void answerQuestion(String answer) {
    final chat = currentChat;
    if (chat == null) return;
    // Clear the interactive state on the last assistant message
    final lastAssistant = chat.messages.lastWhere(
      (m) => m.role == 'assistant' && m.pendingQuestion != null,
      orElse: () => ChatMessageModel(role: 'assistant', content: ''),
    );
    lastAssistant.pendingQuestion = null;
    lastAssistant.pendingOptions = [];
    notifyListeners();
    // Send the answer as a user message
    sendMessage(answer);
  }

  /// Process the next queued message for this chat after its stream finishes.
  Future<void> _processQueueForChat(String chatId) async {
    if (_isChatStreaming(chatId)) return;
    if (_cancellingChats[chatId] == true) return;

    while (true) {
      final nextIndex = _messageQueue.indexWhere(
        (entry) => _normalizeQueueChatId(entry['chatId']) == chatId,
      );
      if (nextIndex < 0) return;

      final queued = _messageQueue.removeAt(nextIndex);
      notifyListeners();

      if (_findChatById(chatId) == null) {
        continue;
      }

      await _sendMessageToChat(
        chatId,
        queued['text'] as String? ?? '',
        attachments:
            (queued['attachments'] as List<dynamic>?)?.cast<String>() ?? [],
        overrideCascadeMode: queued['cascadeMode'] as String?,
        isVoice: queued['isVoice'] as bool? ?? false,
        voiceDurationSecs:
            (queued['voiceDurationSecs'] as num?)?.toDouble() ?? 0,
        audioFilePath: queued['audioFilePath'] as String?,
      );
      return;
    }
  }

  int _renderedTurnCount = 0;
  bool _isAttaching = false;

  /// Merge `/v1/cascade/list` into [sessionStates] (used by chat list spinner).
  void _applySessionStatesFromList(List<Map<String, dynamic>> sessions) {
    final newStates = <String, String>{};
    for (final s in sessions) {
      final id = s['cascade_id'] as String?;
      final state = s['state'] as String?;
      if (id != null && state != null) {
        newStates[id] = state;
      }
    }
    bool changed = sessionStates.length != newStates.length;
    if (!changed) {
      for (final k in newStates.keys) {
        if (sessionStates[k] != newStates[k]) {
          changed = true;
          break;
        }
      }
    }
    if (changed) {
      sessionStates = newStates;
      notifyListeners();
    }
  }

  Future<void> _refreshSessionStatesFromServer() async {
    try {
      final sessions = await _api.fetchCascadeSessions();
      _applySessionStatesFromList(sessions);
    } catch (_) {}
  }

  /// List tab would show running/busy from /cascade/list until the server catches up;
  /// keep those rows idle while [_cancelledChats] is set (cleared on next user send).
  void _reapplyCancelledSessionOverrides() {
    if (_cancelledChats.isEmpty) return;
    final next = Map<String, String>.from(sessionStates);
    var changed = false;
    for (final c in chatHistory) {
      final cid = c.cascadeId;
      if (cid == null || _cancelledChats[c.id] != true) continue;
      final st = next[cid];
      if (st == 'running' || st == 'busy') {
        next[cid] = 'idle';
        changed = true;
      }
    }
    if (changed) {
      sessionStates = next;
      notifyListeners();
    }
  }

  void _startIdlePolling() {
    if (!_idlePollingEnabled) return;
    _idleTimer?.cancel();
    _idleTimer = Timer.periodic(const Duration(seconds: 3), (timer) async {
      // Update global session states for the side navigation / list view
      try {
        final sessions = await _api.fetchCascadeSessions();
        _applySessionStatesFromList(sessions);
        _reapplyCancelledSessionOverrides();
      } catch (_) {}

      // Skip if already streaming, attaching, in background, or no chat
      if (_isChatStreaming(currentChatId) ||
          _isAttaching ||
          _isInBackground ||
          currentChatId == null)
        return;
      final chat = currentChat;
      if (chat == null || chat.cascadeId == null) return;

      try {
        final statusRes = await _api.getCascadeStatus(chat.cascadeId!);
        if (statusRes == null) return;

        final status = statusRes['status'] as String?;
        final turnCount = (statusRes['turnCount'] as num?)?.toInt() ?? 0;
        final chunkCount = (statusRes['chunkCount'] as num?)?.toInt() ?? 0;

        if (status == 'not_found' || status == 'idle') {
          if (status == 'not_found') _renderedTurnCount = 0;
          return;
        }

        if (_cancelledChats[chat.id] == true) {
          _renderedTurnCount = turnCount;
          return;
        }

        final shouldAttach = _shouldAttachDuringIdlePoll(
          status: status,
          turnCount: turnCount,
          chunkCount: chunkCount,
          renderedTurnCount: _renderedTurnCount,
        );

        if (shouldAttach) {
          _isAttaching = true;
          try {
            await _attachToBackgroundStream(chat);
            _renderedTurnCount = turnCount > 0 ? turnCount : 1;
          } finally {
            _isAttaching = false;
          }
        }
      } catch (e) {
        // ignore network errors in polling
      }
    });
  }

  void _stopIdlePolling() {
    _idleTimer?.cancel();
    _idleTimer = null;
  }

  Future<void> _attachToBackgroundStream(ChatSession chat) async {
    if (_isChatStreaming(chat.id)) return;

    ChatMessageModel? assistantMsg;
    if (chat.messages.isNotEmpty && chat.messages.last.role == 'assistant') {
      assistantMsg = chat.messages.last;
    }

    if (assistantMsg == null) {
      assistantMsg = ChatMessageModel(role: 'assistant', content: '');
      chat.messages.add(assistantMsg);
    }

    final backupContent = assistantMsg.content;
    final backupThoughts = List<String>.from(assistantMsg.thoughts);
    final backupSteps = List<dynamic>.from(assistantMsg.steps);
    assistantMsg.content = '';
    assistantMsg.thoughts.clear();
    assistantMsg.steps.clear();

    _markChatStreaming(chat.id);
    notifyListeners();

    try {
      await _resumeFromCascade(
        chat.cascadeId!,
        chat,
        assistantMsg,
        backupContent: backupContent,
        backupThoughts: backupThoughts,
        backupSteps: backupSteps,
      );
    } catch (e) {
      debugPrint('Background attach error: $e');
      _cleanUpStreamingState(chat.id);
    }
  }

  @visibleForTesting
  Future<void> attachToBackgroundStreamForTesting(ChatSession chat) async {
    await _attachToBackgroundStream(chat);
  }
}
