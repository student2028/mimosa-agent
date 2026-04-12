import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

/// Renders a single tool-call step as an expandable card.
///
/// Data fields from server via SSE:
///   title        — display title (e.g. "正在执行终端")
///   toolType     — "run_command", "file_edit", "search_web", etc.
///   status       — 1 (running), 3 (done), 5 (error)
///   arguments    — stringified args or JSON
///   commandLine  — command string (for run_command)
///   query        — search query (for search_web)
///   url          — URL (for browse/read_url)
///   content      — output / result text
///   description  — short description
///   error        — error message
///   stepIndex    — step number
class ToolStepWidget extends StatefulWidget {
  final Map<String, dynamic> step;

  /// When set with [onCancelStep], a cancel control is shown for running terminal steps (webui parity).
  final String? cascadeId;
  final Future<bool> Function(int stepIndex)? onCancelStep;

  const ToolStepWidget({
    super.key,
    required this.step,
    this.cascadeId,
    this.onCancelStep,
  });

  @override
  State<ToolStepWidget> createState() => _ToolStepWidgetState();
}

class _ToolStepWidgetState extends State<ToolStepWidget> {
  late bool _expanded;
  bool _cancelBusy = false;
  bool _cancelledLocal = false;

  @override
  void initState() {
    super.initState();
    final status = _normalizeStatus(widget.step['status']);
    _expanded = status == 'running';
  }

  @override
  void didUpdateWidget(ToolStepWidget oldWidget) {
    super.didUpdateWidget(oldWidget);
    final newStatus = _normalizeStatus(widget.step['status']);
    final oldStatus = _normalizeStatus(oldWidget.step['status']);
    if (oldStatus == 'running' && newStatus != 'running') {
      // Auto-collapse when step finishes, unless user manually opened
    } else if (newStatus == 'running' && oldStatus != 'running') {
      setState(() => _expanded = true);
    }
    if (oldWidget.step['stepIndex'] != widget.step['stepIndex'] ||
        oldWidget.cascadeId != widget.cascadeId) {
      _cancelledLocal = false;
      _cancelBusy = false;
    }
  }

  int? get _stepIndex {
    final v = widget.step['stepIndex'];
    if (v is int) return v;
    if (v is num) return v.toInt();
    return null;
  }

  Future<void> _onCancelStep() async {
    final idx = _stepIndex;
    final cb = widget.onCancelStep;
    final cascade = widget.cascadeId;
    if (idx == null || cb == null || cascade == null || cascade.isEmpty) {
      return;
    }
    setState(() => _cancelBusy = true);
    final ok = await cb(idx);
    if (!mounted) return;
    setState(() {
      _cancelBusy = false;
      if (ok) _cancelledLocal = true;
    });
    if (!ok && mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('取消失败'),
          duration: Duration(seconds: 2),
        ),
      );
    }
  }

  String? get _args {
    final step = widget.step;
    final raw =
        step['arguments'] ??
        step['commandLine'] ??
        step['query'] ??
        step['url'];
    if (raw == null) return null;
    if (raw is String) return raw;
    try {
      return const JsonEncoder.withIndent('  ').convert(raw);
    } catch (_) {
      return raw.toString();
    }
  }

  String? get _output {
    final step = widget.step;
    String? text = step['content'] as String?;
    if (text == null || text.isEmpty) {
      text = step['output'] as String?;
    }
    if (text == null || text.isEmpty) {
      text = step['error'] as String?;
    }
    if (text != null) {
      try {
        text = Uri.decodeComponent(text);
      } catch (_) {}
    }
    return (text != null && text.isNotEmpty) ? text : null;
  }

  @override
  Widget build(BuildContext context) {
    final step = widget.step;
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;
    final toolType =
        step['toolType'] as String? ?? step['kind'] as String? ?? 'tool';
    final statusKey = _normalizeStatus(step['status']);

    final title = step['title'] as String? ?? _toolLabel(toolType);
    final args = _args;
    final output = _output;
    final hasBody =
        (args != null && args.isNotEmpty) ||
        (output != null && output.isNotEmpty);
    final durationMs = (step['durationMs'] as num?)?.toDouble();

    final (IconData icon, Color color, bool spin) = switch (statusKey) {
      'running' => (Icons.sync_rounded, const Color(0xFF3370FF), true),
      'done' => (Icons.check_circle_rounded, const Color(0xFF34C759), false),
      'error' => (Icons.error_rounded, const Color(0xFFFF3B30), false),
      _ => (Icons.schedule_rounded, const Color(0xFF8F959E), false),
    };

    return Container(
      margin: const EdgeInsets.only(bottom: 6),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: const Color(0xFFE8E9EB), width: 0.5),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          // Summary row — tappable area expands details; cancel is outside InkWell
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.center,
              children: [
                Expanded(
                  child: InkWell(
                    onTap: hasBody
                        ? () => setState(() => _expanded = !_expanded)
                        : null,
                    borderRadius: BorderRadius.circular(10),
                    child: Row(
                      children: [
                        spin
                            ? SizedBox(
                                width: 18,
                                height: 18,
                                child: CircularProgressIndicator(
                                  strokeWidth: 2,
                                  valueColor: AlwaysStoppedAnimation(color),
                                ),
                              )
                            : Icon(icon, size: 18, color: color),
                        const SizedBox(width: 10),
                        Expanded(
                          child: Text(
                            title,
                            style: TextStyle(
                              color: colorScheme.onSurface,
                              fontSize: 13,
                              fontWeight: FontWeight.w500,
                            ),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                          ),
                        ),
                        const SizedBox(width: 8),
                        // Status badge + duration
                        if (statusKey == 'done' || statusKey == 'error')
                          Container(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 6,
                              vertical: 2,
                            ),
                            decoration: BoxDecoration(
                              color: statusKey == 'done'
                                  ? const Color(0xFF34C759).withValues(alpha: 0.1)
                                  : const Color(0xFFFF3B30).withValues(alpha: 0.1),
                              borderRadius: BorderRadius.circular(4),
                            ),
                            child: Text(
                              statusKey == 'done' ? '执行成功' : '执行失败',
                              style: TextStyle(
                                fontSize: 11,
                                fontWeight: FontWeight.w500,
                                color: statusKey == 'done'
                                    ? const Color(0xFF34C759)
                                    : const Color(0xFFFF3B30),
                              ),
                            ),
                          ),
                        if (durationMs != null && durationMs > 0) ...[
                          const SizedBox(width: 6),
                          Text(
                            _formatDuration(durationMs),
                            style: TextStyle(
                              fontSize: 11,
                              color: colorScheme.secondary,
                              fontFamily: 'monospace',
                            ),
                          ),
                        ],
                        const SizedBox(width: 4),
                        if (hasBody)
                          AnimatedRotation(
                            turns: _expanded ? 0.5 : 0,
                            duration: const Duration(milliseconds: 200),
                            child: Icon(
                              Icons.expand_more_rounded,
                              size: 20,
                              color: Colors.grey[400],
                            ),
                          ),
                      ],
                    ),
                  ),
                ),
                if (_shouldShowStepCancel(toolType, step))
                  Padding(
                    padding: const EdgeInsets.only(left: 6),
                    child: _buildStepCancelButton(colorScheme),
                  ),
              ],
            ),
          ),

          // Expandable body
          if (_expanded && hasBody)
            Container(
              width: double.infinity,
              decoration: const BoxDecoration(
                border: Border(
                  top: BorderSide(color: Color(0xFFF0F1F3), width: 0.5),
                ),
              ),
              padding: const EdgeInsets.fromLTRB(12, 8, 12, 12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  if (args != null && args.isNotEmpty)
                    _StepSection(
                      label: _argsLabel(toolType),
                      content: args,
                      isTerminal: false,
                      color: colorScheme,
                    ),
                  if (output != null && output.isNotEmpty) ...[
                    if (args != null && args.isNotEmpty)
                      const SizedBox(height: 8),
                    _StepSection(
                      label: 'Output',
                      content: output,
                      isTerminal: _isTerminalType(toolType),
                      color: colorScheme,
                    ),
                  ],
                ],
              ),
            ),
        ],
      ),
    );
  }

  bool _shouldShowStepCancel(String toolType, Map<String, dynamic> step) {
    if (widget.cascadeId == null || widget.cascadeId!.isEmpty) return false;
    if (widget.onCancelStep == null) return false;
    if (_stepIndex == null) return false;
    if (_stepCancelledOnServer(step)) return true;
    return _isStepRunningRaw(step['status']) || _cancelledLocal;
  }

  bool _stepCancelledOnServer(Map<String, dynamic> step) {
    final s = step['status'];
    return s is int && s == 6;
  }

  Widget _buildStepCancelButton(ColorScheme colorScheme) {
    final serverCancelled = _stepCancelledOnServer(widget.step);
    if (serverCancelled || _cancelledLocal) {
      return Text(
        '已取消',
        style: TextStyle(
          fontSize: 11,
          fontWeight: FontWeight.w500,
          color: colorScheme.secondary,
        ),
      );
    }
    return TextButton(
      onPressed: _cancelBusy ? null : _onCancelStep,
      style: TextButton.styleFrom(
        minimumSize: Size.zero,
        tapTargetSize: MaterialTapTargetSize.shrinkWrap,
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
        foregroundColor: const Color(0xFFE11D48),
      ),
      child: Text(
        _cancelBusy ? '取消中…' : '取消',
        style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
      ),
    );
  }

  /// Matches webui: LS step status 1 / 2 = in progress.
  static bool _isStepRunningRaw(dynamic status) {
    if (status is int) return status == 1 || status == 2;
    if (status is String) {
      return status == 'running' ||
          status == 'pending' ||
          status == 'in_progress';
    }
    return false;
  }

  static String _normalizeStatus(dynamic status) {
    if (status is int) {
      return switch (status) {
        1 => 'running',
        2 => 'running',
        3 => 'done',
        5 => 'error',
        6 => 'done',
        _ => 'done',
      };
    }
    if (status is String) {
      if (status == 'done' || status == 'running' || status == 'error') {
        return status;
      }
    }
    return 'running';
  }

  static bool _isTerminalType(String toolType) {
    return toolType == 'run_command' ||
        toolType == 'bash' ||
        toolType == 'terminal';
  }

  static String _argsLabel(String toolType) {
    return switch (toolType) {
      'bash' || 'terminal' || 'run_command' => 'Bash',
      'file_edit' || 'edit_file' => 'File',
      'file_read' || 'read_file' => 'Path',
      'web_search' || 'search' || 'search_web' => 'Query',
      'browser' || 'browse' || 'read_url_content' => 'URL',
      _ => 'Arguments',
    };
  }

  static String _formatDuration(double ms) {
    if (ms < 1000) return '${ms.toStringAsFixed(0)}ms';
    final secs = ms / 1000;
    if (secs < 60) return '${secs.toStringAsFixed(2)}s';
    final mins = secs / 60;
    return '${mins.toStringAsFixed(1)}min';
  }

  static String _toolLabel(String toolType) {
    return switch (toolType) {
      'bash' || 'terminal' || 'run_command' => '正在执行终端',
      'file_edit' || 'edit_file' => '正在编辑文件',
      'file_read' || 'read_file' => '正在读取文件',
      'web_search' || 'search' || 'search_web' => '正在搜索',
      'browser' || 'browse' || 'read_url_content' => '正在浏览网页',
      'finish' => '已完成',
      'inform' => '正在通知',
      'planner' || 'planner_step' => '正在规划',
      'todo_list' || 'todo_write' => '任务列表',
      'thinking' || 'thought' => '正在思考',
      _ => '正在执行 $toolType',
    };
  }
}



/// A titled code/text section with line numbers inside an expanded step.
class _StepSection extends StatelessWidget {
  final String label;
  final String content;
  final bool isTerminal;
  final ColorScheme color;

  const _StepSection({
    required this.label,
    required this.content,
    required this.isTerminal,
    required this.color,
  });

  @override
  Widget build(BuildContext context) {
    final lines = content.endsWith('\n')
        ? content.substring(0, content.length - 1).split('\n')
        : content.split('\n');

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        // Section header: label + copy icon
        Row(
          children: [
            Text(
              label,
              style: TextStyle(
                fontSize: 12,
                fontWeight: FontWeight.w500,
                color: color.secondary,
              ),
            ),
            const Spacer(),
            GestureDetector(
              onTap: () {
                Clipboard.setData(ClipboardData(text: content));
                ScaffoldMessenger.of(context).showSnackBar(
                  const SnackBar(
                    content: Text('已复制'),
                    duration: Duration(seconds: 1),
                  ),
                );
              },
              child: Icon(
                Icons.copy_rounded,
                size: 14,
                color: Colors.grey[400],
              ),
            ),
          ],
        ),
        const SizedBox(height: 4),
        // Code body with line numbers
        Container(
          width: double.infinity,
          constraints: const BoxConstraints(maxHeight: 260),
          decoration: BoxDecoration(
            color: isTerminal
                ? const Color(0xFF1E293B)
                : const Color(0xFFF5F6F7),
            borderRadius: BorderRadius.circular(8),
          ),
          child: SingleChildScrollView(
            child: SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: Padding(
                padding: const EdgeInsets.symmetric(vertical: 8),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: List.generate(lines.length, (i) {
                    final lineNumColor = isTerminal
                        ? const Color(0xFF4B5563)
                        : const Color(0xFFB0B5BD);
                    final textColor = isTerminal
                        ? const Color(0xFF34D399)
                        : const Color(0xFF1F2329);
                    return Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        SizedBox(
                          width: 36,
                          child: Text(
                            '${i + 1}',
                            textAlign: TextAlign.right,
                            style: TextStyle(
                              fontFamily: 'monospace',
                              fontSize: 12,
                              height: 1.5,
                              color: lineNumColor,
                            ),
                          ),
                        ),
                        const SizedBox(width: 10),
                        SelectableText(
                          lines[i],
                          style: TextStyle(
                            fontFamily: 'monospace',
                            fontSize: 12,
                            height: 1.5,
                            color: textColor,
                          ),
                        ),
                      ],
                    );
                  }),
                ),
              ),
            ),
          ),
        ),
      ],
    );
  }
}
