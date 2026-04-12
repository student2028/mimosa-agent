class ArenaParticipant {
  final String participantId;
  String name;
  String avatar;
  String kind; // 'agent' or 'user'
  String? agentProfileId;

  ArenaParticipant({
    required this.participantId,
    required this.name,
    this.avatar = '🤖',
    this.kind = 'agent',
    this.agentProfileId,
  });

  factory ArenaParticipant.fromJson(Map<String, dynamic> json) {
    final metadata = json['metadata'] as Map<String, dynamic>? ?? {};
    return ArenaParticipant(
      participantId:
          json['participant_id'] as String? ?? json['id'] as String? ?? '',
      name: json['name'] as String? ?? '',
      avatar: (metadata['agent_profile_avatar'] as String?)?.isNotEmpty == true
          ? metadata['agent_profile_avatar'] as String
          : (json['avatar'] as String? ?? '🤖'),
      kind: json['kind'] as String? ?? 'agent',
      agentProfileId: metadata['agent_profile_id'] as String?,
    );
  }
}

class ArenaMessage {
  final String? participantId;
  String speakerName;
  String avatar;
  String content;
  int timestamp;
  String kind; // 'agent', 'user', 'system'

  ArenaMessage({
    this.participantId,
    required this.speakerName,
    this.avatar = '🤖',
    required this.content,
    required this.timestamp,
    this.kind = 'agent',
  });

  factory ArenaMessage.fromJson(Map<String, dynamic> json) {
    return ArenaMessage(
      participantId: json['participant_id'] as String?,
      speakerName:
          json['speaker_name'] as String? ?? json['name'] as String? ?? '',
      avatar: json['avatar'] as String? ?? '🤖',
      content: json['content'] as String? ?? '',
      timestamp:
          json['timestamp'] as int? ?? DateTime.now().millisecondsSinceEpoch,
      kind: json['kind'] as String? ?? 'agent',
    );
  }
}

class ArenaSession {
  final String id;
  String title;
  String status; // active, concluded
  String goal;
  String policy; // handoff, round_robin, manual
  List<ArenaParticipant> participants;
  List<ArenaMessage> messages;
  Map<String, dynamic> metadata;
  int createdAt;

  ArenaSession({
    required this.id,
    required this.title,
    this.status = 'active',
    this.goal = '',
    this.policy = 'handoff',
    List<ArenaParticipant>? participants,
    List<ArenaMessage>? messages,
    Map<String, dynamic>? metadata,
    int? createdAt,
  }) : participants = participants ?? [],
       messages = messages ?? [],
       metadata = metadata ?? {},
       createdAt = createdAt ?? DateTime.now().millisecondsSinceEpoch;

  factory ArenaSession.fromJson(Map<String, dynamic> json) {
    // Participants can be a List (from to_dict) or Map (from internal)
    List<ArenaParticipant> parsedParticipants = [];
    final rawP = json['participants'];
    if (rawP is List) {
      parsedParticipants = rawP
          .whereType<Map<String, dynamic>>()
          .map((p) => ArenaParticipant.fromJson(p))
          .toList();
    } else if (rawP is Map<String, dynamic>) {
      for (final entry in rawP.entries) {
        if (entry.value is Map<String, dynamic>) {
          parsedParticipants.add(ArenaParticipant.fromJson(entry.value));
        }
      }
    }

    // Goal: top-level 'goal' or inside task_state
    final taskState = json['task_state'] as Map<String, dynamic>?;
    final goal = (json['goal'] as String?)?.isNotEmpty == true
        ? json['goal'] as String
        : (taskState?['goal'] as String? ?? json['task_goal'] as String? ?? '');

    // Status: discussion_state.status > discussion_status > status
    final discussionState = json['discussion_state'] as Map<String, dynamic>?;
    final status =
        discussionState?['status'] as String? ??
        json['discussion_status'] as String? ??
        json['status'] as String? ??
        'active';

    // Policy
    final policy =
        json['orchestration_policy'] as String? ??
        json['policy'] as String? ??
        'handoff';

    // created_at: server sends float (unix seconds), convert to int millis
    int parsedCreatedAt = DateTime.now().millisecondsSinceEpoch;
    final rawCreatedAt = json['created_at'];
    if (rawCreatedAt is num) {
      if (rawCreatedAt > 1e12) {
        parsedCreatedAt = rawCreatedAt.toInt(); // already millis
      } else {
        parsedCreatedAt = (rawCreatedAt * 1000).toInt(); // seconds -> millis
      }
    }

    return ArenaSession(
      id: json['arena_id'] as String? ?? json['id'] as String? ?? '',
      title: json['title'] as String? ?? 'Group Chat',
      status: status,
      goal: goal,
      policy: policy,
      participants: parsedParticipants,
      messages: [],
      metadata: json['metadata'] is Map<String, dynamic>
          ? json['metadata'] as Map<String, dynamic>
          : {},
      createdAt: parsedCreatedAt,
    );
  }
}
