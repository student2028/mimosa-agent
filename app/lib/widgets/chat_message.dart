import 'dart:convert';
import 'dart:io';
import 'package:http/http.dart' as http;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_markdown/flutter_markdown.dart';
import 'package:markdown/markdown.dart' as markdown_pkg;
import 'package:path_provider/path_provider.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:just_audio/just_audio.dart';
import '../states/settings_state.dart';
import 'tool_step.dart';
import 'tts_button.dart';

/// HTTP headers for markdown/network images (Referer for Baidu / XHS anti-hotlink).
Map<String, String> imageFetchHeadersForUrl(String imageUrl) {
  const base = {
    'User-Agent':
        'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/130 Mobile Safari/537.36',
    'Accept': 'image/webp,image/apng,image/*,*/*;q=0.8',
  };
  final uri = Uri.tryParse(imageUrl);
  if (uri == null || uri.host.isEmpty) {
    return Map<String, String>.from(base);
  }
  final host = uri.host.toLowerCase();
  final headers = Map<String, String>.from(base);
  if (host.contains('baidu') ||
      host.endsWith('.bdimg.com') ||
      host.contains('bdstatic')) {
    headers['Referer'] = 'https://baike.baidu.com/';
  } else if (host.contains('xhscdn') ||
      host.contains('xiaohongshu') ||
      host.endsWith('.127.net')) {
    headers['Referer'] = 'https://www.xiaohongshu.com/';
  }
  return headers;
}

class ChatMessage extends StatelessWidget {
  final String text;
  final bool isUser;
  final List<String> thoughts;
  final List<dynamic> steps;
  final List<String> attachments;
  final bool isStreaming;
  final VoidCallback? onRetry;
  final VoidCallback? onCopy;
  final String? pendingQuestion;
  final List<String> pendingOptions;
  final void Function(String)? onOptionSelected;
  final int? timestamp;

  // Voice message fields
  final bool isVoice;
  final double voiceDurationSecs;
  final String? audioFilePath;

  /// When set with [onCancelStep], running tool rows can cancel the current command (webui parity).
  final String? cascadeId;
  final Future<bool> Function(int stepIndex)? onCancelStep;

  const ChatMessage({
    super.key,
    required this.text,
    required this.isUser,
    this.thoughts = const [],
    this.steps = const [],
    this.attachments = const [],
    this.isStreaming = false,
    this.onRetry,
    this.onCopy,
    this.pendingQuestion,
    this.pendingOptions = const [],
    this.onOptionSelected,
    this.timestamp,
    this.isVoice = false,
    this.voiceDurationSecs = 0,
    this.audioFilePath,
    this.cascadeId,
    this.onCancelStep,
  });

  String _formatTimestamp(int ts) {
    final date = DateTime.fromMillisecondsSinceEpoch(ts);
    final hour = date.hour.toString().padLeft(2, '0');
    final minute = date.minute.toString().padLeft(2, '0');
    return '$hour:$minute';
  }

  bool get _hasStepsOrThoughts =>
      (!isUser && thoughts.join('').trim().isNotEmpty) ||
      (!isUser && steps.isNotEmpty);

  @override
  Widget build(BuildContext context) {
    if (isUser) return _buildUserMessage(context);
    return _buildAssistantMessage(context);
  }

  // ─── User message: right-aligned bubble ───
  Widget _buildUserMessage(BuildContext context) {
    final colorScheme = Theme.of(context).colorScheme;

    // Voice message: render a playback bubble
    if (isVoice && audioFilePath != null) {
      return Padding(
        padding: const EdgeInsets.only(bottom: 12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.end,
          children: [
            _VoiceBubble(
              audioFilePath: audioFilePath!,
              durationSecs: voiceDurationSecs,
            ),
          ],
        ),
      );
    }

    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.end,
        children: [
          if (attachments.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(bottom: 6),
              child: _buildImageAttachments(),
            ),
          if (text.isNotEmpty)
            Container(
              constraints: BoxConstraints(
                maxWidth: MediaQuery.of(context).size.width * 0.75,
              ),
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
              decoration: BoxDecoration(
                color: colorScheme.onSurface,
                borderRadius: const BorderRadius.only(
                  topLeft: Radius.circular(16),
                  topRight: Radius.circular(4),
                  bottomLeft: Radius.circular(16),
                  bottomRight: Radius.circular(16),
                ),
              ),
              child: SelectableText(
                text,
                style: const TextStyle(
                  color: Colors.white,
                  fontSize: 15,
                  height: 1.5,
                ),
              ),
            ),
        ],
      ),
    );
  }

  // ─── Assistant message: left-aligned with avatar ───
  Widget _buildAssistantMessage(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (_hasStepsOrThoughts) _buildCollapsibleSteps(theme),
          if (text.isEmpty && isStreaming)
            _buildStreamingIndicator(colorScheme),
          if (text.isNotEmpty) _buildMarkdownBody(context, theme),
          if (timestamp != null && text.isNotEmpty && !isStreaming)
            Padding(
              padding: const EdgeInsets.only(top: 4, left: 12),
              child: Text(
                _formatTimestamp(timestamp!),
                style: TextStyle(
                  color: colorScheme.onSurface.withValues(alpha: 0.4),
                  fontSize: 11,
                ),
              ),
            ),
          if (pendingQuestion != null && pendingQuestion!.isNotEmpty && pendingOptions.isNotEmpty)
            _buildInteractiveOptions(context, colorScheme),
          if (text.isNotEmpty && !isStreaming && (pendingQuestion == null || pendingOptions.isEmpty))
            _buildActionButtons(context, colorScheme),
        ],
      ),
    );
  }

  /// Interactive options card for ask_user_question
  Widget _buildInteractiveOptions(
    BuildContext context,
    ColorScheme colorScheme,
  ) {
    return Container(
      margin: const EdgeInsets.only(top: 10),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: [
            colorScheme.primary.withValues(alpha: 0.06),
            colorScheme.primary.withValues(alpha: 0.02),
          ],
        ),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(
          color: colorScheme.primary.withValues(alpha: 0.15),
          width: 1,
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(
                Icons.help_outline_rounded,
                size: 18,
                color: colorScheme.primary,
              ),
              const SizedBox(width: 8),
              Text(
                '请选择',
                style: TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w600,
                  color: colorScheme.primary,
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          ...pendingOptions.asMap().entries.map((entry) {
            final idx = entry.key;
            final option = entry.value;
            return Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: SizedBox(
                width: double.infinity,
                child: Material(
                  color: Colors.transparent,
                  child: InkWell(
                    onTap: () => onOptionSelected?.call('${idx + 1}'),
                    borderRadius: BorderRadius.circular(10),
                    child: Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 14,
                        vertical: 11,
                      ),
                      decoration: BoxDecoration(
                        color: Colors.white,
                        borderRadius: BorderRadius.circular(10),
                        border: Border.all(
                          color: colorScheme.primary.withValues(alpha: 0.2),
                          width: 1,
                        ),
                        boxShadow: [
                          BoxShadow(
                            color: Colors.black.withValues(alpha: 0.03),
                            blurRadius: 4,
                            offset: const Offset(0, 1),
                          ),
                        ],
                      ),
                      child: Row(
                        children: [
                          Container(
                            width: 24,
                            height: 24,
                            decoration: BoxDecoration(
                              color: colorScheme.primary.withValues(alpha: 0.1),
                              shape: BoxShape.circle,
                            ),
                            child: Center(
                              child: Text(
                                '${idx + 1}',
                                style: TextStyle(
                                  fontSize: 12,
                                  fontWeight: FontWeight.w700,
                                  color: colorScheme.primary,
                                ),
                              ),
                            ),
                          ),
                          const SizedBox(width: 10),
                          Expanded(
                            child: Text(
                              option,
                              style: TextStyle(
                                fontSize: 14,
                                color: colorScheme.onSurface,
                                fontWeight: FontWeight.w500,
                              ),
                            ),
                          ),
                          Icon(
                            Icons.arrow_forward_ios_rounded,
                            size: 14,
                            color: colorScheme.primary.withValues(alpha: 0.4),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
            );
          }),
        ],
      ),
    );
  }

  // ─── "隐藏步骤" collapsible group ───
  Widget _buildCollapsibleSteps(ThemeData theme) {
    final thoughtText = thoughts.join('');
    final hasThoughts = thoughtText.trim().isNotEmpty;

    return _StepsGroup(
      thoughts: hasThoughts ? thoughtText : null,
      steps: steps,
      isStreaming: isStreaming,
      cascadeId: cascadeId,
      onCancelStep: onCancelStep,
    );
  }

  Widget _buildImageAttachments() {
    return Wrap(
      spacing: 8,
      runSpacing: 8,
      alignment: WrapAlignment.end,
      children: attachments.map((dataUri) {
        Uint8List? bytes;
        try {
          final b64 = dataUri.split(',').last;
          bytes = base64Decode(b64);
        } catch (_) {}
        if (bytes == null) {
          return Container(
            width: 120,
            height: 90,
            decoration: BoxDecoration(
              color: const Color(0xFFF0F1F5),
              borderRadius: BorderRadius.circular(8),
            ),
            child: const Icon(Icons.broken_image, color: Colors.grey),
          );
        }
        return Builder(
          builder: (context) => GestureDetector(
            onTap: () {
              showDialog(
                context: context,
                builder: (_) => Dialog(
                  backgroundColor: Colors.transparent,
                  insetPadding: EdgeInsets.zero,
                  child: Stack(
                    alignment: Alignment.center,
                    children: [
                      InteractiveViewer(
                        panEnabled: true,
                        minScale: 0.5,
                        maxScale: 4.0,
                        child: Image.memory(bytes!, fit: BoxFit.contain),
                      ),
                      Positioned(
                        top: 40,
                        right: 20,
                        child: IconButton(
                          icon: const Icon(Icons.close, color: Colors.white, size: 30),
                          onPressed: () => Navigator.pop(context),
                        ),
                      ),
                    ],
                  ),
                ),
              );
            },
            child: ClipRRect(
              borderRadius: BorderRadius.circular(10),
              child: Image.memory(bytes!, width: 120, height: 90, fit: BoxFit.cover),
            ),
          ),
        );
      }).toList(),
    );
  }

  Widget _buildStreamingIndicator(ColorScheme colorScheme) {
    return Padding(
      padding: const EdgeInsets.only(top: 4, bottom: 8),
      child: Row(
        children: [
          SizedBox(
            width: 16,
            height: 16,
            child: CircularProgressIndicator(
              strokeWidth: 2,
              valueColor: AlwaysStoppedAnimation(colorScheme.primary),
            ),
          ),
          const SizedBox(width: 8),
          Text(
            '正在思考...',
            style: TextStyle(color: colorScheme.secondary, fontSize: 13),
          ),
        ],
      ),
    );
  }

  Widget _buildMarkdownBody(BuildContext context, ThemeData theme) {
    final colorScheme = theme.colorScheme;
    final backendUrl = context.read<SettingsState>().backendUrl;

    return Padding(
      padding: const EdgeInsets.only(top: 2),
      child: MarkdownBody(
        data: text,
        selectable: true,
        softLineBreak: true,
        sizedImageBuilder: (config) {
          String url = config.uri.toString();
          if (url.startsWith('/')) {
            url = '$backendUrl/v1/fs?path=${Uri.encodeComponent(url)}';
          }
          var imageUrl = url;
          if (imageUrl.startsWith('//')) {
            imageUrl = 'https:$imageUrl';
          }
          final alt = config.alt;
          return Padding(
            padding: const EdgeInsets.symmetric(vertical: 8),
            child: ClipRRect(
              borderRadius: BorderRadius.circular(10),
              child: GestureDetector(
                onTap: () {
                  // Tap to view full-screen or fallback to browser
                  showDialog(
                    context: context,
                    builder: (_) => Dialog(
                      backgroundColor: Colors.transparent,
                      insetPadding: EdgeInsets.zero,
                      child: Stack(
                        alignment: Alignment.center,
                        children: [
                          GestureDetector(
                            onTap: () => Navigator.pop(context),
                            child: Container(color: Colors.black54),
                          ),
                          InteractiveViewer(
                            panEnabled: true,
                            minScale: 0.5,
                            maxScale: 4.0,
                            child: RobustNetworkImage(
                              imageUrl: imageUrl,
                              fit: BoxFit.contain,
                              imageProxyBaseUrl: backendUrl,
                              imageProxyToken:
                                  context.read<SettingsState>().authToken,
                            ),
                          ),
                          Positioned(
                            top: 40,
                            right: 20,
                            child: IconButton(
                              icon: const Icon(Icons.close, color: Colors.white, size: 30),
                              onPressed: () => Navigator.pop(context),
                            ),
                          ),
                        ],
                      ),
                    ),
                  );
                },
                child: RobustNetworkImage(
                  imageUrl: imageUrl,
                  width: config.width ?? double.infinity,
                  height: config.height,
                  fit: BoxFit.fitWidth,
                  alt: alt,
                  imageProxyBaseUrl: backendUrl,
                  imageProxyToken: context.read<SettingsState>().authToken,
                ),
              ),
            ),
          );
        },
        onTapLink: (String text, String? href, String title) async {
          if (href == null) return;
          String url = href;
          if (url.startsWith('/')) {
            url = '$backendUrl/v1/fs?path=${Uri.encodeComponent(url)}';
          }
          final uri = Uri.parse(url);
          if (await canLaunchUrl(uri)) {
            await launchUrl(uri, mode: LaunchMode.externalApplication);
          } else {
            if (context.mounted) {
              ScaffoldMessenger.of(context).showSnackBar(
                const SnackBar(
                  content: Text('无法打开链接'),
                  duration: Duration(seconds: 1),
                ),
              );
            }
          }
        },
        builders: {'code': _CodeBlockBuilder()},
        styleSheet: MarkdownStyleSheet(
          p: TextStyle(color: colorScheme.onSurface, fontSize: 15, height: 1.6),
          h1: TextStyle(
            color: colorScheme.onSurface,
            fontSize: 22,
            fontWeight: FontWeight.bold,
          ),
          h2: TextStyle(
            color: colorScheme.onSurface,
            fontSize: 18,
            fontWeight: FontWeight.bold,
          ),
          h3: TextStyle(
            color: colorScheme.onSurface,
            fontSize: 16,
            fontWeight: FontWeight.bold,
          ),
          listBullet: TextStyle(color: colorScheme.onSurface),
          code: TextStyle(
            backgroundColor: const Color(0xFFF0F1F5),
            color: const Color(0xFFD63384),
            fontFamily: 'monospace',
            fontSize: 13,
          ),
          codeblockDecoration: const BoxDecoration(),
          tableHead: TextStyle(
            color: colorScheme.onSurface,
            fontWeight: FontWeight.bold,
          ),
          tableBody: TextStyle(color: colorScheme.onSurface),
          tableBorder: TableBorder.all(
            color: const Color(0xFFDEE0E3),
            width: 0.5,
          ),
          tableCellsPadding: const EdgeInsets.all(8),
          blockquoteDecoration: BoxDecoration(
            border: Border(
              left: BorderSide(color: colorScheme.primary, width: 3),
            ),
            color: colorScheme.primary.withValues(alpha: 0.04),
          ),
          blockquotePadding: const EdgeInsets.fromLTRB(12, 8, 12, 8),
        ),
      ),
    );
  }

  Widget _buildActionButtons(BuildContext context, ColorScheme colorScheme) {
    return Padding(
      padding: const EdgeInsets.only(top: 8),
      child: Row(
        children: [
          _ActionButton(
            icon: Icons.copy_outlined,
            label: '复制',
            onTap: () {
              Clipboard.setData(ClipboardData(text: text));
              ScaffoldMessenger.of(context).showSnackBar(
                const SnackBar(
                  content: Text('已复制到剪贴板'),
                  duration: Duration(seconds: 1),
                ),
              );
            },
          ),
          if (onRetry != null) ...[
            const SizedBox(width: 4),
            _ActionButton(
              icon: Icons.refresh_rounded,
              label: '重做',
              onTap: onRetry!,
            ),
          ],
          const SizedBox(width: 4),
          TtsButton(text: text),
          const SizedBox(width: 4),
          _ActionButton(
            icon: Icons.code_rounded,
            label: '源码',
            onTap: () => _showSourceSheet(context, colorScheme),
          ),
        ],
      ),
    );
  }

  void _showSourceSheet(BuildContext context, ColorScheme colorScheme) {
    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      builder: (_) => DraggableScrollableSheet(
        expand: false,
        initialChildSize: 0.5,
        maxChildSize: 0.85,
        builder: (context, scrollController) => Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text(
                    'Markdown 源码',
                    style: TextStyle(
                      color: colorScheme.onSurface,
                      fontSize: 16,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  IconButton(
                    icon: Icon(
                      Icons.copy_rounded,
                      color: colorScheme.secondary,
                      size: 18,
                    ),
                    onPressed: () {
                      Clipboard.setData(ClipboardData(text: text));
                      Navigator.pop(context);
                    },
                  ),
                ],
              ),
              const Divider(),
              Expanded(
                child: SingleChildScrollView(
                  controller: scrollController,
                  child: SelectableText(
                    text,
                    style: const TextStyle(
                      color: Color(0xFF1F2329),
                      fontFamily: 'monospace',
                      fontSize: 13,
                      height: 1.5,
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

// ─── Collapsible "隐藏步骤" group (stateful for expand/collapse) ───
class _StepsGroup extends StatefulWidget {
  final String? thoughts;
  final List<dynamic> steps;
  final bool isStreaming;
  final String? cascadeId;
  final Future<bool> Function(int stepIndex)? onCancelStep;

  const _StepsGroup({
    required this.thoughts,
    required this.steps,
    required this.isStreaming,
    this.cascadeId,
    this.onCancelStep,
  });

  @override
  State<_StepsGroup> createState() => _StepsGroupState();
}

class _StepsGroupState extends State<_StepsGroup> {
  bool _groupExpanded = false;

  @override
  Widget build(BuildContext context) {
    final hasContent = widget.thoughts != null || widget.steps.isNotEmpty;
    if (!hasContent) return const SizedBox.shrink();

    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      decoration: BoxDecoration(
        color: const Color(0xFFF7F8FA),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: const Color(0xFFE8E9EB), width: 0.5),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          // "隐藏步骤" / "显示步骤" header
          InkWell(
            onTap: () => setState(() => _groupExpanded = !_groupExpanded),
            borderRadius: BorderRadius.circular(12),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
              child: Row(
                children: [
                  AnimatedRotation(
                    turns: _groupExpanded ? 0 : -0.25,
                    duration: const Duration(milliseconds: 200),
                    child: const Icon(
                      Icons.expand_more_rounded,
                      size: 20,
                      color: Color(0xFF646A73),
                    ),
                  ),
                  const SizedBox(width: 6),
                  Text(
                    _groupExpanded ? '隐藏步骤' : '显示步骤',
                    style: const TextStyle(
                      fontSize: 14,
                      fontWeight: FontWeight.w500,
                      color: Color(0xFF646A73),
                    ),
                  ),
                ],
              ),
            ),
          ),
          // Expanded content
          if (_groupExpanded)
            Padding(
              padding: const EdgeInsets.fromLTRB(10, 0, 10, 10),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  if (widget.thoughts != null)
                    _ThoughtCard(text: widget.thoughts!),
                  ...widget.steps.map((step) {
                    if (step is Map<String, dynamic>) {
                      return ToolStepWidget(
                        step: step,
                        cascadeId: widget.cascadeId,
                        onCancelStep: widget.onCancelStep,
                      );
                    }
                    return const SizedBox.shrink();
                  }),
                ],
              ),
            ),
        ],
      ),
    );
  }
}

// ─── Thought expandable card (the Q/lightbulb section) ───
class _ThoughtCard extends StatefulWidget {
  final String text;
  const _ThoughtCard({required this.text});

  @override
  State<_ThoughtCard> createState() => _ThoughtCardState();
}

class _ThoughtCardState extends State<_ThoughtCard> {
  bool _expanded = true;

  String get _title {
    final lines = widget.text.trim().split('\n');
    final firstLine = lines.first.trim();
    if (firstLine.length > 30) return '${firstLine.substring(0, 30)}…';
    return firstLine;
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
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
          InkWell(
            onTap: () => setState(() => _expanded = !_expanded),
            borderRadius: BorderRadius.circular(10),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
              child: Row(
                children: [
                  Container(
                    width: 22,
                    height: 22,
                    decoration: BoxDecoration(
                      color: const Color(0xFFFFF7ED),
                      borderRadius: BorderRadius.circular(6),
                    ),
                    child: const Icon(
                      Icons.tips_and_updates_rounded,
                      size: 14,
                      color: Color(0xFFF59E0B),
                    ),
                  ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      _title,
                      style: TextStyle(
                        color: theme.colorScheme.onSurface,
                        fontSize: 13,
                        fontWeight: FontWeight.w500,
                      ),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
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
          if (_expanded)
            Container(
              width: double.infinity,
              padding: const EdgeInsets.fromLTRB(12, 0, 12, 12),
              child: Text(
                widget.text.trim(),
                style: TextStyle(
                  color: Colors.grey[600],
                  fontSize: 13,
                  height: 1.6,
                ),
              ),
            ),
        ],
      ),
    );
  }
}

// ─── Action button pill ───
class _ActionButton extends StatelessWidget {
  final IconData icon;
  final String label;
  final VoidCallback onTap;

  const _ActionButton({
    required this.icon,
    required this.label,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(6),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(6),
            border: Border.all(color: const Color(0xFFE8E9EB)),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(icon, size: 14, color: const Color(0xFF8F959E)),
              const SizedBox(width: 4),
              Text(
                label,
                style: const TextStyle(color: Color(0xFF8F959E), fontSize: 12),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

// ─── Code block builder with line numbers ───
class _CodeBlockBuilder extends MarkdownElementBuilder {
  @override
  Widget? visitElementAfter(
    markdown_pkg.Element element,
    TextStyle? preferredStyle,
  ) {
    final code = element.textContent;
    String? language;
    if (element.attributes.containsKey('class')) {
      final cls = element.attributes['class'] ?? '';
      if (cls.startsWith('language-')) {
        language = cls.substring(9);
      }
    }

    final lines = code.endsWith('\n')
        ? code.substring(0, code.length - 1).split('\n')
        : code.split('\n');

    return Builder(
      builder: (context) => Container(
        margin: const EdgeInsets.symmetric(vertical: 6),
        decoration: BoxDecoration(
          color: const Color(0xFFF7F8FA),
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: const Color(0xFFE8E9EB), width: 0.5),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            // Header: language label + copy
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
              decoration: const BoxDecoration(
                color: Color(0xFFEFF0F1),
                borderRadius: BorderRadius.vertical(top: Radius.circular(10)),
              ),
              child: Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Text(
                    language ?? 'code',
                    style: const TextStyle(
                      color: Color(0xFF646A73),
                      fontSize: 12,
                      fontWeight: FontWeight.w500,
                    ),
                  ),
                  GestureDetector(
                    onTap: () {
                      Clipboard.setData(ClipboardData(text: code));
                      ScaffoldMessenger.of(context).showSnackBar(
                        const SnackBar(
                          content: Text('代码已复制'),
                          duration: Duration(seconds: 1),
                        ),
                      );
                    },
                    child: Icon(
                      Icons.copy_rounded,
                      size: 15,
                      color: Colors.grey[500],
                    ),
                  ),
                ],
              ),
            ),
            // Code body with line numbers
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: Padding(
                padding: const EdgeInsets.symmetric(vertical: 10),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: List.generate(lines.length, (i) {
                    return Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        SizedBox(
                          width: 40,
                          child: Text(
                            '${i + 1}',
                            textAlign: TextAlign.right,
                            style: const TextStyle(
                              fontFamily: 'monospace',
                              fontSize: 13,
                              height: 1.5,
                              color: Color(0xFFB0B5BD),
                            ),
                          ),
                        ),
                        const SizedBox(width: 12),
                        SelectableText(
                          lines[i],
                          style: const TextStyle(
                            fontFamily: 'monospace',
                            fontSize: 13,
                            height: 1.5,
                            color: Color(0xFF1F2329),
                          ),
                        ),
                      ],
                    );
                  }),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// A highly robust Image widget that uses `http.get` explicitly to avoid
/// the notorious Flutter `Image.network` bug where custom headers (like User-Agent/Referer)
/// are dropped upon redirects. This ensures XHS/Baidu images load successfully.
class RobustNetworkImage extends StatefulWidget {
  final String imageUrl;
  final double? width;
  final double? height;
  final BoxFit fit;
  final String? alt;
  /// Same backend as [ApiService] — used for `/v1/proxy-image` when direct fetch fails.
  final String? imageProxyBaseUrl;
  final String? imageProxyToken;

  const RobustNetworkImage({
    super.key,
    required this.imageUrl,
    this.width,
    this.height,
    this.fit = BoxFit.cover,
    this.alt,
    this.imageProxyBaseUrl,
    this.imageProxyToken,
  });

  @override
  State<RobustNetworkImage> createState() => _RobustNetworkImageState();
}

class _RobustNetworkImageState extends State<RobustNetworkImage> {
  File? _imageFile;
  bool _isLoading = false;
  String? _error;
  bool _useNativeNetwork = true;

  @override
  void initState() {
    super.initState();
    // Default to Image.network fast path. No need to fetch manually yet.
  }

  Future<void> _fetchImageFallback() async {
    setState(() {
      _isLoading = true;
      _error = null;
    });

    try {
      final uri = Uri.parse(widget.imageUrl);

      // Secondary path: Download to physical file
      final tempDir = await getTemporaryDirectory();
      final String fileName = '${uri.hashCode}.png';
      final File tempFile = File('${tempDir.path}/$fileName');

      if (!await tempFile.exists()) {
        final headers = imageFetchHeadersForUrl(widget.imageUrl);
        var response = await http
            .get(uri, headers: headers)
            .timeout(const Duration(seconds: 10));
        final int primaryStatus = response.statusCode;

        if (response.statusCode != 200) {
          final base = widget.imageProxyBaseUrl?.trim();
          final tok = widget.imageProxyToken?.trim();
          if (base != null &&
              base.isNotEmpty &&
              tok != null &&
              tok.isNotEmpty) {
            final proxyUrl = Uri.parse('$base/v1/proxy-image').replace(
              queryParameters: {'url': widget.imageUrl},
            );
            response = await http
                .get(proxyUrl, headers: {'Authorization': 'Bearer $tok'})
                .timeout(const Duration(seconds: 20));
          }
        }
        final int backendStatus = response.statusCode;

        if (response.statusCode == 200) {
          await tempFile.writeAsBytes(response.bodyBytes);
        } else {
          final proxyUri = Uri.parse(
            'https://wsrv.nl/?url=${Uri.encodeComponent(widget.imageUrl)}',
          );
          final proxyResponse = await http
              .get(proxyUri)
              .timeout(const Duration(seconds: 10));
          if (proxyResponse.statusCode == 200) {
            await tempFile.writeAsBytes(proxyResponse.bodyBytes);
          } else {
            throw Exception(
              'Primary $primaryStatus, backend $backendStatus, wsrv ${proxyResponse.statusCode}',
            );
          }
        }
      }

      if (mounted) {
        setState(() {
          _imageFile = tempFile;
          _isLoading = false;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _error = 'Fallback also failed: ${e.toString()}';
          _isLoading = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_useNativeNetwork) {
      return Image.network(
        widget.imageUrl,
        fit: widget.fit,
        width: widget.width,
        height: widget.height,
        headers: imageFetchHeadersForUrl(widget.imageUrl),
        errorBuilder: (context, error, stackTrace) {
          WidgetsBinding.instance.addPostFrameCallback((_) {
            if (mounted && _useNativeNetwork) {
              setState(() {
                _useNativeNetwork = false;
              });
              _fetchImageFallback();
            }
          });
          return Container(
            width: widget.width ?? double.infinity,
            height: widget.height ?? 150,
            alignment: Alignment.center,
            child: const CircularProgressIndicator(strokeWidth: 2),
          );
        },
        loadingBuilder: (context, child, loadingProgress) {
          if (loadingProgress == null) return child;
          return Container(
            width: widget.width ?? double.infinity,
            height: widget.height ?? 150,
            alignment: Alignment.center,
            child: const CircularProgressIndicator(strokeWidth: 2),
          );
        },
      );
    }

    if (_isLoading) {
      return Container(
        width: widget.width ?? double.infinity,
        height: widget.height ?? 150,
        decoration: BoxDecoration(
          color: const Color(0xFFF7F8FA),
          borderRadius: BorderRadius.circular(10),
        ),
        child: Center(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const SizedBox(
                width: 24,
                height: 24,
                child: CircularProgressIndicator(strokeWidth: 2),
              ),
              const SizedBox(height: 8),
              Text(
                '二次强行下载中...',
                style: TextStyle(
                  color: Theme.of(context).colorScheme.secondary,
                  fontSize: 12,
                ),
              ),
            ],
          ),
        ),
      );
    }

    if (_error != null || _imageFile == null) {
      // Fallback Card
      final colorScheme = Theme.of(context).colorScheme;
      return GestureDetector(
        onTap: () async {
          final u = Uri.parse(widget.imageUrl);
          if (await canLaunchUrl(u)) {
            await launchUrl(u, mode: LaunchMode.externalApplication);
          }
        },
        child: Container(
          width: double.infinity,
          padding: const EdgeInsets.all(14),
          decoration: BoxDecoration(
            color: const Color(0xFFF7F8FA),
            borderRadius: BorderRadius.circular(10),
            border: Border.all(
              color: const Color(0xFFE8E9EB),
            ),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Container(
                    width: 40,
                    height: 40,
                    decoration: BoxDecoration(
                      color: colorScheme.primary.withValues(alpha: 0.1),
                      borderRadius: BorderRadius.circular(10),
                    ),
                    child: Icon(
                      Icons.image_rounded,
                      color: colorScheme.primary,
                      size: 22,
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          widget.alt?.isNotEmpty == true ? widget.alt! : '图片',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            color: colorScheme.onSurface,
                            fontSize: 14,
                            fontWeight: FontWeight.w500,
                          ),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          '点击在浏览器中查看',
                          style: TextStyle(
                            color: colorScheme.primary,
                            fontSize: 12,
                          ),
                        ),
                      ],
                    ),
                  ),
                  Icon(
                    Icons.open_in_new_rounded,
                    size: 16,
                    color: colorScheme.primary,
                  ),
                ],
              ),
              const SizedBox(height: 6),
              Text(
                _error ?? '加载失败',
                style: const TextStyle(color: Colors.redAccent, fontSize: 9),
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
              ),
            ],
          ),
        ),
      );
    }

    return Image.file(
      _imageFile!,
      width: widget.width ?? double.infinity,
      height: widget.height,
      fit: widget.fit,
      errorBuilder: (context, error, stackTrace) {
        // If the local file we downloaded isn't a valid image (e.g., HTML block page), show fallback
        final colorScheme = Theme.of(context).colorScheme;
        return Container(
          width: double.infinity,
          padding: const EdgeInsets.all(14),
          decoration: BoxDecoration(
            color: const Color(0xFFF7F8FA),
            borderRadius: BorderRadius.circular(10),
            border: Border.all(color: const Color(0xFFE8E9EB)),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Icon(Icons.broken_image_rounded, color: colorScheme.error, size: 22),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Text(
                      '下载的文件不是有效图片 (服务器可能拦截)',
                      style: TextStyle(color: colorScheme.onSurface, fontSize: 13),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 6),
              Text(
                error.toString(),
                style: const TextStyle(color: Colors.redAccent, fontSize: 9),
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
              ),
            ],
          ),
        );
      },
    );
  }
}

// ─── Voice Bubble (user voice message playback) ───
class _VoiceBubble extends StatefulWidget {
  final String audioFilePath;
  final double durationSecs;

  const _VoiceBubble({
    required this.audioFilePath,
    required this.durationSecs,
  });

  @override
  State<_VoiceBubble> createState() => _VoiceBubbleState();
}

class _VoiceBubbleState extends State<_VoiceBubble>
    with SingleTickerProviderStateMixin {
  final AudioPlayer _player = AudioPlayer();
  bool _isPlaying = false;
  late AnimationController _waveAnim;

  @override
  void initState() {
    super.initState();
    _waveAnim = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 800),
    );
    _player.playerStateStream.listen((state) {
      if (!mounted) return;
      final playing = state.playing;
      final completed = state.processingState == ProcessingState.completed;
      if (completed && _isPlaying) {
        setState(() => _isPlaying = false);
        _waveAnim.stop();
        _player.seek(Duration.zero);
        _player.pause();
      } else if (playing != _isPlaying) {
        setState(() => _isPlaying = playing);
        if (playing) {
          _waveAnim.repeat(reverse: true);
        } else {
          _waveAnim.stop();
        }
      }
    });
  }

  @override
  void dispose() {
    _waveAnim.dispose();
    _player.dispose();
    super.dispose();
  }

  Future<void> _toggle() async {
    try {
      if (_isPlaying) {
        await _player.pause();
      } else {
        if (_player.audioSource == null) {
          await _player.setFilePath(widget.audioFilePath);
        }
        await _player.play();
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('播放失败: $e')),
        );
      }
    }
  }

  String _formatDuration(double secs) {
    final total = secs.round();
    if (total < 60) return '$total"';
    final m = total ~/ 60;
    final s = total % 60;
    return '$m\'${s.toString().padLeft(2, "0")}"';
  }

  @override
  Widget build(BuildContext context) {
    // Bubble width scales with duration (min 100, max 220)
    final width = (100.0 + widget.durationSecs * 4).clamp(100.0, 220.0);

    return GestureDetector(
      onTap: _toggle,
      child: Container(
        width: width,
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        decoration: BoxDecoration(
          gradient: const LinearGradient(
            colors: [Color(0xFF07C160), Color(0xFF06AD56)],
          ),
          borderRadius: const BorderRadius.only(
            topLeft: Radius.circular(16),
            topRight: Radius.circular(4),
            bottomLeft: Radius.circular(16),
            bottomRight: Radius.circular(16),
          ),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            // Duration label
            Text(
              _formatDuration(widget.durationSecs),
              style: const TextStyle(
                color: Colors.white,
                fontSize: 15,
                fontWeight: FontWeight.w500,
              ),
            ),
            const Spacer(),
            // Animated wave bars
            AnimatedBuilder(
              animation: _waveAnim,
              builder: (ctx, _) {
                return Row(
                  mainAxisSize: MainAxisSize.min,
                  children: List.generate(3, (i) {
                    final barHeight = _isPlaying
                        ? 8.0 + 8.0 * (((_waveAnim.value + i * 0.3) % 1.0))
                        : 8.0;
                    return Container(
                      width: 3,
                      height: barHeight,
                      margin: const EdgeInsets.symmetric(horizontal: 1),
                      decoration: BoxDecoration(
                        color: Colors.white,
                        borderRadius: BorderRadius.circular(1.5),
                      ),
                    );
                  }),
                );
              },
            ),
            const SizedBox(width: 6),
            // Play/Pause icon
            Icon(
              _isPlaying ? Icons.pause_rounded : Icons.play_arrow_rounded,
              color: Colors.white,
              size: 20,
            ),
          ],
        ),
      ),
    );
  }
}
