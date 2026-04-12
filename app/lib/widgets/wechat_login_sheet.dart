import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';
import '../services/api_service.dart';

/// Prefer [login_url], then legacy [qrcode_url], then [liteapp_url].
String? wechatLoginUrlFromMap(Map<String, dynamic> m) {
  for (final key in ['login_url', 'qrcode_url', 'liteapp_url']) {
    final v = m[key];
    if (v is String && v.trim().isNotEmpty) return v.trim();
  }
  return null;
}

String? _trimStr(dynamic v) {
  if (v is String && v.trim().isNotEmpty) return v.trim();
  return null;
}

/// Dialog: fetch login link from server, poll until confirmed or error.
Future<void> showWeChatLoginSheet(BuildContext context) async {
  final api = ApiService();
  String? sessionId;
  String? loginUrl;
  String? liteappUrl;
  String statusLine = '正在获取登录链接…';

  try {
    final start = await api.wechatLoginQrStart();
    sessionId = start['session_id'] as String?;
    loginUrl = wechatLoginUrlFromMap(start);
    liteappUrl = _trimStr(start['liteapp_url']);
    statusLine = (start['message'] as String?) ?? '优先用微信直接打开链接完成授权';
  } catch (e) {
    if (!context.mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text('获取登录链接失败: $e')),
    );
    return;
  }

  if (sessionId == null || loginUrl == null) {
    if (!context.mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('服务器未返回登录链接')),
    );
    return;
  }

  if (!context.mounted) return;
  await showDialog<void>(
    context: context,
    barrierDismissible: false,
    builder: (ctx) {
      return _WeChatLoginPollDialog(
        api: api,
        sessionId: sessionId!,
        initialLoginUrl: loginUrl!,
        initialLiteappUrl: liteappUrl,
        initialMessage: statusLine,
      );
    },
  );
}

class _WeChatLoginPollDialog extends StatefulWidget {
  const _WeChatLoginPollDialog({
    required this.api,
    required this.sessionId,
    required this.initialLoginUrl,
    required this.initialMessage,
    this.initialLiteappUrl,
  });

  final ApiService api;
  final String sessionId;
  final String initialLoginUrl;
  final String initialMessage;
  final String? initialLiteappUrl;

  @override
  State<_WeChatLoginPollDialog> createState() => _WeChatLoginPollDialogState();
}

class _WeChatLoginPollDialogState extends State<_WeChatLoginPollDialog> {
  late String _loginUrl;
  String? _liteappUrl;
  late String _message;
  var _pollStopped = false;

  @override
  void initState() {
    super.initState();
    _loginUrl = widget.initialLoginUrl;
    _liteappUrl = widget.initialLiteappUrl;
    _message = widget.initialMessage;
    unawaited(_pollLoop());
  }

  @override
  void dispose() {
    _pollStopped = true;
    super.dispose();
  }

  /// One in-flight status request at a time (server can take tens of seconds).
  Future<void> _pollLoop() async {
    while (mounted && !_pollStopped) {
      await _pollOnce();
      if (_pollStopped || !mounted) break;
      await Future<void>.delayed(const Duration(seconds: 2));
    }
  }

  Future<void> _pollOnce() async {
    try {
      final st = await widget.api.wechatLoginQrStatus(widget.sessionId);
      final s = st['status'] as String? ?? '';
      final msg = st['message'] as String? ?? '';
      if (!mounted || _pollStopped) return;
      setState(() {
        _message = msg.isNotEmpty ? msg : _message;
        final primary = _trimStr(st['login_url']) ?? _trimStr(st['qrcode_url']);
        if (primary != null) {
          _loginUrl = primary;
        }
        final lite = _trimStr(st['liteapp_url']);
        if (lite != null) {
          _liteappUrl = lite;
        }
      });
      if (s == 'confirmed') {
        _pollStopped = true;
        if (mounted) {
          Navigator.of(context).pop();
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              content: Text(
                msg.isNotEmpty ? msg : '微信登录成功，请重启微信 Channel 或执行 ./start.sh channels',
              ),
            ),
          );
        }
      } else if (s == 'error' || s == 'expired') {
        _pollStopped = true;
        if (mounted) {
          setState(() => _message = msg);
        }
      }
    } catch (e) {
      if (!mounted || _pollStopped) return;
      setState(() {
        _message = '与服务器连接不稳定，自动重试中…';
      });
    }
  }

  Future<void> _copyLink() async {
    await Clipboard.setData(ClipboardData(text: _loginUrl));
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('主链接已复制')),
    );
  }

  Future<void> _launchUri(Uri uri, {required bool preferWeixin}) async {
    if (!await canLaunchUrl(uri)) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('无法打开该链接')),
      );
      return;
    }
    if (preferWeixin) {
      try {
        final ok = await launchUrl(
          uri,
          mode: LaunchMode.externalNonBrowserApplication,
        );
        if (ok) return;
      } catch (_) {}
    }
    await launchUrl(uri, mode: LaunchMode.externalApplication);
  }

  Future<void> _openInWeChat() async {
    final uri = Uri.tryParse(_loginUrl);
    if (uri == null) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('链接格式无效')),
      );
      return;
    }
    await _launchUri(uri, preferWeixin: true);
  }

  Future<void> _openInBrowser() async {
    final uri = Uri.tryParse(_loginUrl);
    if (uri == null) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('链接格式无效')),
      );
      return;
    }
    await _launchUri(uri, preferWeixin: false);
  }

  Future<void> _openLiteappFallback() async {
    final u = _liteappUrl;
    if (u == null || u.isEmpty) return;
    final uri = Uri.tryParse(u);
    if (uri == null) return;
    await _launchUri(uri, preferWeixin: false);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final showLiteFallback = _liteappUrl != null &&
        _liteappUrl!.isNotEmpty &&
        _liteappUrl != _loginUrl;

    return Dialog(
      insetPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 24),
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 420, maxHeight: 560),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 18, 8, 0),
              child: Row(
                children: [
                  Icon(Icons.chat_rounded, color: scheme.primary, size: 22),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      '微信登录',
                      style: theme.textTheme.titleMedium
                          ?.copyWith(fontWeight: FontWeight.w600),
                    ),
                  ),
                  IconButton(
                    icon: const Icon(Icons.close),
                    onPressed: () {
                      _pollStopped = true;
                      Navigator.of(context).pop();
                    },
                  ),
                ],
              ),
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 8, 20, 0),
              child: Text(
                _message,
                style: theme.textTheme.bodySmall
                    ?.copyWith(color: scheme.onSurfaceVariant),
              ),
            ),
            const SizedBox(height: 12),
            Flexible(
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 20),
                child: DecoratedBox(
                  decoration: BoxDecoration(
                    color: scheme.surfaceContainerHighest.withValues(alpha: 0.65),
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(color: scheme.outlineVariant),
                  ),
                  child: Scrollbar(
                    thumbVisibility: true,
                    child: SingleChildScrollView(
                      padding: const EdgeInsets.all(14),
                      child: SelectableText(
                        _loginUrl,
                        style: theme.textTheme.bodyMedium?.copyWith(
                          fontFamily: 'monospace',
                          fontSize: 12,
                          height: 1.35,
                        ),
                      ),
                    ),
                  ),
                ),
              ),
            ),
            const SizedBox(height: 12),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 20),
              child: FilledButton.icon(
                onPressed: _openInWeChat,
                icon: const Icon(Icons.chat_rounded, size: 22),
                label: const Text('用微信打开'),
              ),
            ),
            const SizedBox(height: 8),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 20),
              child: Row(
                children: [
                  Expanded(
                    child: FilledButton.tonalIcon(
                      onPressed: _copyLink,
                      icon: const Icon(Icons.copy_rounded, size: 20),
                      label: const Text('复制链接'),
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: OutlinedButton.icon(
                      onPressed: _openInBrowser,
                      icon: const Icon(Icons.open_in_browser_rounded, size: 20),
                      label: const Text('浏览器'),
                    ),
                  ),
                ],
              ),
            ),
            if (showLiteFallback) ...[
              const SizedBox(height: 4),
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 20),
                child: TextButton(
                  onPressed: _openLiteappFallback,
                  child: const Text('备用：liteapp 网页链接'),
                ),
              ),
            ],
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 10, 20, 18),
              child: Text(
                '无需在同一台手机上再扫二维码：点「用微信打开」即可走 Claw 授权。完成后本窗口会自动关闭。',
                style: theme.textTheme.labelSmall
                    ?.copyWith(color: scheme.outline),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
