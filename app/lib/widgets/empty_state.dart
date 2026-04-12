import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../states/chat_state.dart';

class EmptyState extends StatelessWidget {
  const EmptyState({super.key});

  final List<Map<String, String>> suggestions = const [
    {'icon': '🌤', 'title': '查天气', 'prompt': '查询许昌明天天气并总结要点'},
    {'icon': '📂', 'title': '分析代码', 'prompt': '帮我分析这个仓库的核心入口文件'},
    {'icon': '⚡', 'title': '写脚本', 'prompt': '写一个 bash 脚本并在执行前先说明参数'},
    {'icon': '🖥', 'title': '系统信息', 'prompt': '检查本机电脑配置'},
    {'icon': '💾', 'title': '磁盘内存', 'prompt': '查看当前内存和磁盘使用情况'},
    {'icon': '🗂', 'title': '整理桌面', 'prompt': '帮我整理下桌面文件'},
    {'icon': '🎨', 'title': 'Markdown', 'prompt': '请直接用 markdown 展示示例'},
    {'icon': '✍️', 'title': '写作文', 'prompt': '以夏天来了为主题写一篇作文'},
  ];

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    return Center(
      child: SingleChildScrollView(
        child: Padding(
          padding: const EdgeInsets.all(28),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Container(
                width: 72,
                height: 72,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  border: Border.all(
                    color: const Color(0xFF3B82F6).withValues(alpha: 0.4),
                    width: 2.5,
                  ),
                  boxShadow: [
                    BoxShadow(
                      color: const Color(0xFF3B82F6).withValues(alpha: 0.15),
                      blurRadius: 16,
                      offset: const Offset(0, 4),
                    ),
                  ],
                  image: const DecorationImage(
                    image: AssetImage('assets/ai-avatar.png'),
                    fit: BoxFit.cover,
                  ),
                ),
              ),
              const SizedBox(height: 20),
              Text(
                '有什么可以帮你的？',
                style: TextStyle(
                  fontSize: 22,
                  fontWeight: FontWeight.bold,
                  color: colorScheme.onSurface,
                ),
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 8),
              Text(
                '选择模型后即可开始对话，回复实时流式输出',
                style: TextStyle(fontSize: 14, color: colorScheme.secondary),
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 36),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                alignment: WrapAlignment.center,
                children: suggestions
                    .map((s) => _buildSuggestionChip(context, s, colorScheme))
                    .toList(),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildSuggestionChip(
    BuildContext context,
    Map<String, String> s,
    ColorScheme colorScheme,
  ) {
    return GestureDetector(
      onTap: () => context.read<ChatState>().sendMessage(s['prompt']!),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 9),
        decoration: BoxDecoration(
          color: colorScheme.surface,
          borderRadius: BorderRadius.circular(20),
          border: Border.all(color: const Color(0xFFE8E9EB)),
          boxShadow: [
            BoxShadow(
              color: Colors.black.withValues(alpha: 0.03),
              blurRadius: 4,
              offset: const Offset(0, 1),
            ),
          ],
        ),
        child: Text(
          '${s['icon']} ${s['title']}',
          style: TextStyle(color: colorScheme.onSurface, fontSize: 14),
        ),
      ),
    );
  }
}
