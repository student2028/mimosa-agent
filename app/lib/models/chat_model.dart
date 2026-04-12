class ChatMessageModel {
  final String role;
  String content;
  List<String> thoughts;
  List<dynamic> steps;

  /// Image attachments as base64 data URIs (e.g. "data:image/jpeg;base64,...")
  List<String> attachments;

  /// Voice message fields
  bool isVoice;
  double voiceDurationSecs;
  String? audioFilePath;

  /// Interactive state: when agent asks a question with options
  String? pendingQuestion;
  List<String> pendingOptions;

  int timestamp;

  ChatMessageModel({
    required this.role,
    required this.content,
    List<String>? thoughts,
    List<dynamic>? steps,
    List<String>? attachments,
    this.isVoice = false,
    this.voiceDurationSecs = 0,
    this.audioFilePath,
    this.pendingQuestion,
    List<String>? pendingOptions,
    int? timestamp,
  }) : thoughts = thoughts ?? <String>[],
       steps = steps ?? <dynamic>[],
       attachments = attachments ?? <String>[],
       pendingOptions = pendingOptions ?? <String>[],
       timestamp = timestamp ?? DateTime.now().millisecondsSinceEpoch;

  Map<String, dynamic> toJson() => {
    'role': role,
    'content': content,
    'thoughts': thoughts,
    'steps': steps,
    'attachments': attachments,
    if (isVoice) 'isVoice': true,
    if (voiceDurationSecs > 0) 'voiceDurationSecs': voiceDurationSecs,
    if (audioFilePath != null) 'audioFilePath': audioFilePath,
    if (pendingQuestion != null) 'pendingQuestion': pendingQuestion,
    if (pendingOptions.isNotEmpty) 'pendingOptions': pendingOptions,
    'timestamp': timestamp,
  };

  factory ChatMessageModel.fromJson(Map<String, dynamic> json) {
    return ChatMessageModel(
      role: json['role'] as String? ?? 'user',
      content: json['content'] as String? ?? '',
      thoughts:
          (json['thoughts'] as List<dynamic>?)
              ?.map((e) => e as String)
              .toList() ??
          [],
      steps: json['steps'] as List<dynamic>? ?? [],
      attachments:
          (json['attachments'] as List<dynamic>?)
              ?.map((e) => e as String)
              .toList() ??
          [],
      isVoice: json['isVoice'] as bool? ?? false,
      voiceDurationSecs: (json['voiceDurationSecs'] as num?)?.toDouble() ?? 0,
      audioFilePath: json['audioFilePath'] as String?,
      pendingQuestion: json['pendingQuestion'] as String?,
      pendingOptions:
          (json['pendingOptions'] as List<dynamic>?)
              ?.map((e) => e as String)
              .toList() ??
          [],
      timestamp: json['timestamp'] as int?,
    );
  }
}

class ChatSession {
  final String id;
  String title;
  List<ChatMessageModel> messages;
  String? cascadeId;
  String? agentId;
  List<String>? allowedTools;

  /// Engine mode: ask | plan | verify | code (default code).
  String cascadeMode;
  int createdAt;
  int updatedAt;

  ChatSession({
    required this.id,
    required this.title,
    required this.messages,
    this.cascadeId,
    this.agentId,
    this.allowedTools,
    this.cascadeMode = 'code',
    required this.createdAt,
    required this.updatedAt,
  });

  Map<String, dynamic> toJson() => {
    'id': id,
    'title': title,
    'messages': messages.map((m) => m.toJson()).toList(),
    'cascadeId': cascadeId,
    if (agentId != null) 'agentId': agentId,
    if (allowedTools != null) 'allowedTools': allowedTools,
    'cascadeMode': cascadeMode,
    'createdAt': createdAt,
    'updatedAt': updatedAt,
  };

  factory ChatSession.fromJson(Map<String, dynamic> json) {
    return ChatSession(
      id: json['id'] as String,
      title: json['title'] as String? ?? 'New chat',
      messages:
          (json['messages'] as List<dynamic>?)
              ?.map((m) => ChatMessageModel.fromJson(m as Map<String, dynamic>))
              .toList() ??
          [],
      cascadeId: json['cascadeId'] as String?,
      agentId: json['agentId'] as String?,
      allowedTools: (json['allowedTools'] as List<dynamic>?)
          ?.map((e) => e as String)
          .toList(),
      cascadeMode: json['cascadeMode'] as String? ?? 'code',
      createdAt:
          json['createdAt'] as int? ?? DateTime.now().millisecondsSinceEpoch,
      updatedAt:
          json['updatedAt'] as int? ?? DateTime.now().millisecondsSinceEpoch,
    );
  }
}
