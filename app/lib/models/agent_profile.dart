class AgentProfile {
  final String agentId;
  String name;
  String model;
  String avatar;
  List<String> tags;
  String rolePrompt;
  List<String> allowedTools;
  List<String> skills;
  String toolSet;

  AgentProfile({
    required this.agentId,
    required this.name,
    this.model = '',
    this.avatar = '🤖',
    List<String>? tags,
    this.rolePrompt = '',
    List<String>? allowedTools,
    List<String>? skills,
    this.toolSet = '',
  }) : tags = tags ?? [],
       allowedTools = allowedTools ?? [],
       skills = skills ?? [];

  Map<String, dynamic> toJson() => {
    'agent_id': agentId,
    'name': name,
    'model': model,
    'avatar': avatar,
    'tags': tags,
    'role_prompt': rolePrompt,
    'allowed_tools': allowedTools,
    'skills': skills,
    if (toolSet.isNotEmpty) 'tool_set': toolSet,
  };

  factory AgentProfile.fromJson(Map<String, dynamic> json) {
    return AgentProfile(
      agentId: json['agent_id'] as String? ?? '',
      name: json['name'] as String? ?? '',
      model: json['model'] as String? ?? '',
      avatar: json['avatar'] as String? ?? '🤖',
      tags:
          (json['tags'] as List<dynamic>?)?.map((e) => e as String).toList() ??
          [],
      rolePrompt: json['role_prompt'] as String? ?? '',
      allowedTools:
          (json['allowed_tools'] as List<dynamic>?)
              ?.map((e) => e as String)
              .toList() ??
          [],
      skills:
          (json['skills'] as List<dynamic>?)
              ?.map((e) => e as String)
              .toList() ??
          [],
      toolSet: json['tool_set'] as String? ?? '',
    );
  }
}
