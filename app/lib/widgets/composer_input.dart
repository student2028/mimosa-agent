import 'dart:convert';
import 'dart:io';
import 'dart:async';
import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:image_picker/image_picker.dart';
import 'package:speech_to_text/speech_to_text.dart' as stt;
import 'package:record/record.dart';
import 'package:path_provider/path_provider.dart';
import '../states/chat_state.dart';
import 'workdir_picker_sheet.dart';

class ComposerInput extends StatefulWidget {
  const ComposerInput({super.key});

  @override
  State<ComposerInput> createState() => _ComposerInputState();
}

class _CascadeModeOption {
  const _CascadeModeOption({required this.id, required this.label});
  final String id;
  final String label;
}

const _kCascadeModeOptions = <_CascadeModeOption>[
  _CascadeModeOption(id: 'ask', label: '问答'),
  _CascadeModeOption(id: 'plan', label: '规划'),
  _CascadeModeOption(id: 'verify', label: '验证'),
  _CascadeModeOption(id: 'code', label: '代码'),
  _CascadeModeOption(id: 'bughunter', label: '修虫'),
];

class _ComposerInputState extends State<ComposerInput> {
  final TextEditingController _controller = TextEditingController();
  final ImagePicker _picker = ImagePicker();
  final List<String> _attachmentDataUris = [];
  final List<String> _attachmentPaths = [];
  bool _hasText = false;

  // Speech-to-text
  final stt.SpeechToText _speech = stt.SpeechToText();
  bool _speechAvailable = false;
  bool _isListening = false;
  String _textBeforeListening = '';

  stt.LocaleName? _systemLocale;

  // Voice recording (long-press)
  final AudioRecorder _audioRecorder = AudioRecorder();
  bool _isVoiceRecording = false;
  bool _willCancelVoice = false;
  DateTime? _voiceRecordStart;
  Timer? _voiceTimer;
  String _voiceTimerText = '0:00';
  String? _recordingPath;

  @override
  void initState() {
    super.initState();
    _controller.addListener(() {
      final has = _controller.text.trim().isNotEmpty;
      if (has != _hasText) setState(() => _hasText = has);
    });
    _initSpeech();
  }

  Future<void> _initSpeech() async {
    _speechAvailable = await _speech.initialize(
      onStatus: (status) {
        if (mounted) {
          if ((status == 'notListening' || status == 'done') && _isListening) {
            setState(() => _isListening = false);
          }
        }
      },
      onError: (error) {
        if (mounted) {
          setState(() => _isListening = false);
        }
      },
    );
    if (_speechAvailable) {
      try {
        _systemLocale = await _speech.systemLocale();
      } catch (_) {}
    }
    if (mounted) setState(() {});
  }

  /// Start one listen session (called initially and on auto-restart)
  void _startListenSession() async {
    try {
      await _speech.listen(
        onResult: (result) {
          if (mounted) {
            final recognized = result.recognizedWords;
            if (recognized.isNotEmpty) {
              final suffix = _textBeforeListening.isEmpty ? '' : ' ';
              final newText = '$_textBeforeListening$suffix$recognized';
              if (_controller.text != newText) {
                _controller.text = newText;
                _controller.selection = TextSelection.collapsed(
                  offset: _controller.text.length,
                );
              }
            }
          }
        },
        localeId: _systemLocale?.localeId ?? 'zh_CN',
        listenMode: stt.ListenMode.dictation,
        partialResults: true,
      );
    } catch (e) {
      if (mounted) {
        setState(() => _isListening = false);
      }
    }
  }

  void _toggleListening() async {
    if (_isListening) {
      await _speech.stop();
      if (mounted) setState(() => _isListening = false);
      return;
    }

    if (!_speechAvailable) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('底层引擎不可用，请前往设置确保应用拥有麦克风且手机自带语音助手')),
      );
      return;
    }

    _textBeforeListening = _controller.text;
    setState(() => _isListening = true);
    _startListenSession();
  }

  Future<void> _pickFromSource(ImageSource source) async {
    try {
      final image = await _picker.pickImage(source: source, imageQuality: 80);
      if (image == null || !mounted) return;

      final bytes = await image.readAsBytes();
      if (!mounted) return;

      final b64 = base64Encode(bytes);
      final ext = image.name.split('.').last.toLowerCase();
      final mimeType = (ext == 'png') ? 'image/png' : 'image/jpeg';
      setState(() {
        _attachmentDataUris.add('data:$mimeType;base64,$b64');
        _attachmentPaths.add(image.path);
      });
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              '${source == ImageSource.camera ? '拍照' : '图片选取'}失败: $e',
            ),
          ),
        );
      }
    }
  }

  void _showAttachmentOptions() {
    final theme = Theme.of(context);
    showModalBottomSheet(
      context: context,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
      builder: (sheetContext) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 36,
              height: 4,
              margin: const EdgeInsets.only(top: 10, bottom: 12),
              decoration: BoxDecoration(
                color: Colors.grey[300],
                borderRadius: BorderRadius.circular(2),
              ),
            ),
            ListTile(
              leading: Container(
                width: 40,
                height: 40,
                decoration: BoxDecoration(
                  color: theme.colorScheme.primary.withValues(alpha: 0.1),
                  borderRadius: BorderRadius.circular(10),
                ),
                child: Icon(
                  Icons.camera_alt_rounded,
                  color: theme.colorScheme.primary,
                  size: 22,
                ),
              ),
              title: const Text(
                '拍照',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500),
              ),
              subtitle: const Text(
                '使用相机拍摄照片',
                style: TextStyle(fontSize: 12, color: Color(0xFF8F959E)),
              ),
              onTap: () {
                Navigator.pop(sheetContext);
                _pickFromSource(ImageSource.camera);
              },
            ),
            ListTile(
              leading: Container(
                width: 40,
                height: 40,
                decoration: BoxDecoration(
                  color: const Color(0xFF10B981).withValues(alpha: 0.1),
                  borderRadius: BorderRadius.circular(10),
                ),
                child: const Icon(
                  Icons.photo_library_rounded,
                  color: Color(0xFF10B981),
                  size: 22,
                ),
              ),
              title: const Text(
                '从相册选择',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w500),
              ),
              subtitle: const Text(
                '选择已有的图片',
                style: TextStyle(fontSize: 12, color: Color(0xFF8F959E)),
              ),
              onTap: () {
                Navigator.pop(sheetContext);
                _pickFromSource(ImageSource.gallery);
              },
            ),
            const SizedBox(height: 8),
          ],
        ),
      ),
    );
  }

  void _removeAttachment(int index) {
    setState(() {
      _attachmentDataUris.removeAt(index);
      _attachmentPaths.removeAt(index);
    });
  }

  Future<void> _send() async {
    if (_isListening) {
      await _speech.stop();
      if (mounted) setState(() => _isListening = false);
    }

    final text = _controller.text.trim();
    if (text.isEmpty && _attachmentDataUris.isEmpty) return;

    context.read<ChatState>().sendMessage(
      text,
      attachments: List<String>.from(_attachmentDataUris),
    );
    _controller.clear();
    FocusScope.of(context).unfocus();
    setState(() {
      _attachmentDataUris.clear();
      _attachmentPaths.clear();
    });
  }

  Future<void> _stop() async {
    await context.read<ChatState>().cancelStream();
  }

  String _stripModelSourcePrefix(String raw) {
    var value = raw.trim();
    if (value.isEmpty) return value;
    for (final separator in const ['/', '\\', ':']) {
      if (value.contains(separator)) {
        value = value.split(separator).last.trim();
      }
    }
    return value;
  }

  ({String? provider, String model}) _parseModelIdentity(String raw) {
    String? provider;
    String modelName = raw;

    final firstScore = raw.indexOf('_');
    if (firstScore > 0 && firstScore < 20) {
      final potentialProvider = raw.substring(0, firstScore);
      final slashIdx = raw.indexOf('/');
      if (slashIdx == -1 || firstScore < slashIdx) {
        provider = potentialProvider;
        modelName = raw.substring(firstScore + 1);
      }
    }

    modelName = _stripModelSourcePrefix(modelName);
    return (provider: provider, model: modelName);
  }

  String _formatProviderName(String rawProvider) {
    final lower = rawProvider.toLowerCase();
    if (lower == 'silicon' || lower == 'siliconflow') return 'SiliconFlow';
    if (lower == 'modelscope') return 'ModelScope';
    if (lower == 'volcengine') return 'Volcengine';
    if (lower == 'dashscope') return 'DashScope';
    if (lower == 'openrouter') return 'OpenRouter';
    if (lower == 'local' || lower == 'local2') return 'Local';
    return rawProvider.substring(0, 1).toUpperCase() + rawProvider.substring(1);
  }

  String _shortModelDisplayName(Map<dynamic, dynamic> model) {
    final explicitProvider = model['provider']?.toString();
    final rawLabel = (model['label'] ?? '').toString().trim();
    final rawId = (model['id'] ?? model['model_uid'] ?? rawLabel).toString();

    final parsedId = _parseModelIdentity(rawId);
    final parsedLabel = rawLabel.isNotEmpty
        ? _parseModelIdentity(rawLabel)
        : parsedId;

    final providerRaw =
        (explicitProvider != null && explicitProvider.isNotEmpty)
        ? explicitProvider
        : (parsedId.provider ?? parsedLabel.provider);

    final modelName = parsedLabel.model.isNotEmpty
        ? parsedLabel.model
        : parsedId.model;

    if (providerRaw != null && providerRaw.isNotEmpty) {
      return '${_formatProviderName(providerRaw)} · $modelName';
    }
    return modelName;
  }

  String _selectedModelDisplayName(ChatState chatState) {
    if (chatState.selectedModel.isEmpty) return '选择模型';
    for (final model in chatState.availableModels) {
      if (model is Map && model['id'] == chatState.selectedModel) {
        return _shortModelDisplayName(model);
      }
    }
    final parsed = _parseModelIdentity(chatState.selectedModel);
    if (parsed.provider != null && parsed.provider!.isNotEmpty) {
      return '${_formatProviderName(parsed.provider!)} · ${parsed.model}';
    }
    return parsed.model;
  }

  void _showModelPicker(BuildContext context, ChatState chatState) {
    final models = chatState.availableModels;
    final theme = Theme.of(context);
    if (models.isEmpty) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('暂无可用模型')));
      return;
    }
    showModalBottomSheet(
      context: context,
      builder: (_) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 20, 20, 12),
              child: Text(
                '选择模型',
                style: TextStyle(
                  fontSize: 17,
                  fontWeight: FontWeight.w600,
                  color: theme.colorScheme.onSurface,
                ),
              ),
            ),
            const Divider(height: 1),
            Flexible(
              child: ListView.builder(
                shrinkWrap: true,
                itemCount: models.length,
                itemBuilder: (ctx, i) {
                  final m = models[i];
                  final id = m['id'] ?? '';
                  final label = _shortModelDisplayName(m);
                  final isSelected = id == chatState.selectedModel;
                  return ListTile(
                    title: Text(
                      label,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        color: isSelected
                            ? theme.colorScheme.primary
                            : theme.colorScheme.onSurface,
                        fontWeight: isSelected
                            ? FontWeight.w600
                            : FontWeight.normal,
                      ),
                    ),
                    trailing: isSelected
                        ? Icon(
                            Icons.check_circle,
                            color: theme.colorScheme.primary,
                            size: 20,
                          )
                        : null,
                    onTap: () {
                      chatState.selectModel(id);
                      Navigator.pop(ctx);
                    },
                  );
                },
              ),
            ),
          ],
        ),
      ),
    );
  }

  @override
  void dispose() {
    _speech.stop();
    _audioRecorder.dispose();
    _voiceTimer?.cancel();
    _controller.dispose();
    super.dispose();
  }

  // ── Voice recording (long-press on mic) ──

  Future<void> _startVoiceRecording() async {
    try {
      if (!await _audioRecorder.hasPermission()) {
        if (!mounted) return;
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('需要麦克风权限才能录音')),
        );
        return;
      }

      final dir = await getTemporaryDirectory();
      final ts = DateTime.now().millisecondsSinceEpoch;
      _recordingPath = '${dir.path}/voice_$ts.m4a';

      await _audioRecorder.start(
        const RecordConfig(
          encoder: AudioEncoder.aacLc,
          bitRate: 128000,
          sampleRate: 44100,
        ),
        path: _recordingPath!,
      );

      setState(() {
        _isVoiceRecording = true;
        _willCancelVoice = false;
        _voiceRecordStart = DateTime.now();
        _voiceTimerText = '0:00';
      });

      _voiceTimer = Timer.periodic(const Duration(milliseconds: 200), (_) {
        if (!_isVoiceRecording || _voiceRecordStart == null) return;
        final elapsed = DateTime.now().difference(_voiceRecordStart!).inSeconds;
        final m = elapsed ~/ 60;
        final s = elapsed % 60;
        if (mounted) {
          setState(() => _voiceTimerText = '$m:${s.toString().padLeft(2, "0")}');
        }
      });
    } catch (e) {
      debugPrint('[Voice] Recording start failed: $e');
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('录音失败: $e')),
        );
      }
    }
  }

  Future<void> _stopAndSendVoiceRecording() async {
    if (!_isVoiceRecording) return;
    if (_willCancelVoice) {
      await _cancelVoiceRecording();
      return;
    }
    _voiceTimer?.cancel();
    _voiceTimer = null;

    final duration = _voiceRecordStart != null
        ? DateTime.now().difference(_voiceRecordStart!).inMilliseconds / 1000.0
        : 0.0;

    setState(() => _isVoiceRecording = false);

    try {
      final path = await _audioRecorder.stop();
      if (path == null || path.isEmpty) return;

      if (duration < 0.5) {
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            const SnackBar(content: Text('录音时间太短')),
          );
        }
        // Clean up short recording
        try { await File(path).delete(); } catch (_) {}
        return;
      }

      if (!mounted) return;
      context.read<ChatState>().sendVoiceMessage(
        audioFilePath: path,
        durationSecs: duration,
      );
    } catch (e) {
      debugPrint('[Voice] Stop recording failed: $e');
    }
  }

  Future<void> _cancelVoiceRecording() async {
    if (!_isVoiceRecording) return;
    _voiceTimer?.cancel();
    _voiceTimer = null;
    setState(() {
      _isVoiceRecording = false;
      _willCancelVoice = false;
    });
    try {
      final path = await _audioRecorder.stop();
      if (path != null) {
        try { await File(path).delete(); } catch (_) {}
      }
    } catch (_) {}
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('已取消录音'), duration: Duration(seconds: 1)),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    return Consumer<ChatState>(
      builder: (context, chatState, child) {
        final isCurrentChatStreaming = chatState.isCurrentChatStreaming;
        final canSend = _hasText || _attachmentDataUris.isNotEmpty;
        final queue = chatState.pendingMessages;

        return Container(
          decoration: const BoxDecoration(color: Colors.white),
          child: SafeArea(
            top: false,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [


                // Voice recording indicator
                if (_isVoiceRecording)
                  Container(
                    width: double.infinity,
                    padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 14),
                    decoration: BoxDecoration(
                      gradient: LinearGradient(
                        colors: _willCancelVoice
                            ? [const Color(0xFFFA5151), const Color(0xFFD93B3B)]
                            : [const Color(0xFF07C160), const Color(0xFF06AD56)],
                      ),
                    ),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        Icon(
                          _willCancelVoice ? Icons.delete_outline : Icons.mic,
                          color: Colors.white,
                          size: 22,
                        ),
                        const SizedBox(width: 10),
                        Text(
                          _willCancelVoice ? '松开手指，取消发送' : '录音中  $_voiceTimerText',
                          style: const TextStyle(
                            color: Colors.white,
                            fontSize: 16,
                            fontWeight: FontWeight.w500,
                          ),
                        ),
                      ],
                    ),
                  ),
                // Queued messages panel
                if (queue.isNotEmpty)
                  Container(
                    constraints: const BoxConstraints(maxHeight: 180),
                    margin: const EdgeInsets.fromLTRB(14, 8, 14, 0),
                    padding: const EdgeInsets.fromLTRB(12, 10, 12, 6),
                    decoration: BoxDecoration(
                      color: const Color(0xFFF7F8FA),
                      borderRadius: BorderRadius.circular(12),
                      border: Border.all(
                        color: const Color(0xFFE8E9EB),
                        width: 0.5,
                      ),
                    ),
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          '${queue.length} 个消息排队中',
                          style: TextStyle(
                            color: colorScheme.secondary,
                            fontSize: 12,
                            fontWeight: FontWeight.w500,
                          ),
                        ),
                        const SizedBox(height: 6),
                        Flexible(
                          child: ListView.builder(
                            shrinkWrap: true,
                            padding: EdgeInsets.zero,
                            itemCount: queue.length,
                            itemBuilder: (ctx, i) {
                              final text = queue[i]['text'] as String? ?? '';
                              final preview = text.length > 60
                                  ? '${text.substring(0, 60)}…'
                                  : text;
                              return Padding(
                                padding: const EdgeInsets.only(bottom: 4),
                                child: Row(
                                  children: [
                                    Icon(
                                      Icons.drag_indicator_rounded,
                                      size: 16,
                                      color: colorScheme.secondary.withOpacity(
                                        0.4,
                                      ),
                                    ),
                                    const SizedBox(width: 4),
                                    Expanded(
                                      child: Text(
                                        preview,
                                        style: TextStyle(
                                          color: colorScheme.secondary,
                                          fontSize: 14,
                                        ),
                                        maxLines: 1,
                                        overflow: TextOverflow.ellipsis,
                                      ),
                                    ),
                                    GestureDetector(
                                      onTap: () =>
                                          chatState.removeQueuedMessage(i),
                                      child: Padding(
                                        padding: const EdgeInsets.only(left: 4),
                                        child: Icon(
                                          Icons.close_rounded,
                                          size: 16,
                                          color: colorScheme.secondary
                                              .withOpacity(0.5),
                                        ),
                                      ),
                                    ),
                                  ],
                                ),
                              );
                            },
                          ),
                        ),
                      ],
                    ),
                  ),

                // Attachment preview strip
                if (_attachmentPaths.isNotEmpty)
                  Container(
                    height: 72,
                    padding: const EdgeInsets.symmetric(
                      horizontal: 16,
                      vertical: 4,
                    ),
                    child: ListView.builder(
                      scrollDirection: Axis.horizontal,
                      itemCount: _attachmentPaths.length,
                      itemBuilder: (ctx, i) {
                        return Stack(
                          children: [
                            Container(
                              width: 64,
                              height: 64,
                              margin: const EdgeInsets.only(right: 8),
                              decoration: BoxDecoration(
                                borderRadius: BorderRadius.circular(10),
                                image: kIsWeb
                                    ? null
                                    : DecorationImage(
                                        image: FileImage(
                                          File(_attachmentPaths[i]),
                                        ),
                                        fit: BoxFit.cover,
                                      ),
                                color: const Color(0xFFF0F1F5),
                              ),
                              child: kIsWeb
                                  ? const Icon(Icons.image, color: Colors.grey)
                                  : null,
                            ),
                            Positioned(
                              top: 0,
                              right: 4,
                              child: GestureDetector(
                                onTap: () => _removeAttachment(i),
                                child: Container(
                                  padding: const EdgeInsets.all(2),
                                  decoration: BoxDecoration(
                                    color: Colors.black.withOpacity(0.5),
                                    shape: BoxShape.circle,
                                  ),
                                  child: const Icon(
                                    Icons.close,
                                    size: 14,
                                    color: Colors.white,
                                  ),
                                ),
                              ),
                            ),
                          ],
                        );
                      },
                    ),
                  ),

                // Input bar: [ (+)  text field  (stop/send/mic) ]
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 10, 16, 12),
                  child: AnimatedContainer(
                    duration: const Duration(milliseconds: 200),
                    decoration: BoxDecoration(
                      color: const Color(0xFFF4F5F6),
                      borderRadius: BorderRadius.circular(
                        _isListening ? 16 : 24,
                      ),
                    ),
                    padding: const EdgeInsets.symmetric(
                      horizontal: 4,
                      vertical: 4,
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        Row(
                          crossAxisAlignment: CrossAxisAlignment.end,
                          children: [
                            // (+) button (hide when listening for a cleaner look)
                            if (!_isListening)
                              Padding(
                                padding: const EdgeInsets.only(
                                  left: 4,
                                  bottom: 4,
                                  right: 4,
                                ),
                                child: GestureDetector(
                                  onTap: _showAttachmentOptions,
                                  child: Container(
                                    width: 32,
                                    height: 32,
                                    alignment: Alignment.center,
                                    decoration: BoxDecoration(
                                      color: Colors.transparent,
                                      borderRadius: BorderRadius.circular(16),
                                    ),
                                    child: const Icon(
                                      Icons.add_circle_outline_rounded,
                                      size: 26,
                                      color: Color(0xFF1F2329),
                                    ),
                                  ),
                                ),
                              ),
                            // Text field
                            Expanded(
                              child: TextField(
                                controller: _controller,
                                style: const TextStyle(
                                  color: Color(0xFF1F2329),
                                  fontSize: 15,
                                ),
                                decoration: InputDecoration(
                                  hintText: isCurrentChatStreaming
                                      ? '输入消息排队发送...'
                                      : '发消息或长按说话...',
                                  hintStyle: const TextStyle(
                                    color: Color(0xFF8F959E),
                                    fontSize: 15,
                                    fontWeight: FontWeight.w400,
                                  ),
                                  filled: false,
                                  contentPadding: EdgeInsets.symmetric(
                                    horizontal: _isListening ? 12 : 6,
                                    vertical: 10,
                                  ),
                                  border: InputBorder.none,
                                  enabledBorder: InputBorder.none,
                                  focusedBorder: InputBorder.none,
                                  isDense: true,
                                ),
                                maxLines: 5,
                                minLines: 1,
                                onSubmitted: (_) => _send(),
                              ),
                            ),
                            // Right buttons: Always show Mic. If text exists, show Send.
                            if (!_isListening)
                              Padding(
                                padding: const EdgeInsets.only(
                                  right: 4,
                                  bottom: 4,
                                  left: 4,
                                ),
                                child: Row(
                                  mainAxisSize: MainAxisSize.min,
                                  children: [
                            // Mic button: tap = STT, long-press = voice record
                                    if (!isCurrentChatStreaming)
                                      GestureDetector(
                                        onTap: _toggleListening,
                                        onLongPressStart: (_) => _startVoiceRecording(),
                                        onLongPressEnd: (_) => _stopAndSendVoiceRecording(),
                                        onLongPressMoveUpdate: (details) {
                                          if (!_isVoiceRecording) return;
                                          final shouldCancel = details.localOffsetFromOrigin.dy < -50;
                                          if (shouldCancel != _willCancelVoice) {
                                            setState(() => _willCancelVoice = shouldCancel);
                                          }
                                        },
                                        child: Container(
                                          width: 32,
                                          height: 32,
                                          margin: EdgeInsets.only(
                                            right: canSend ? 4 : 0,
                                          ),
                                          alignment: Alignment.center,
                                          child: const Icon(
                                            Icons.mic,
                                            size: 26,
                                            color: Color(0xFF1F2329),
                                          ),
                                        ),
                                      ),
                                    // Stop generation / Send Button
                                    if (canSend || isCurrentChatStreaming)
                                      GestureDetector(
                                        onTap: isCurrentChatStreaming && !canSend
                                            ? _stop
                                            : _send,
                                        child: Container(
                                          width: 32,
                                          height: 32,
                                          alignment: Alignment.center,
                                          decoration: BoxDecoration(
                                            color: canSend
                                                ? colorScheme.primary
                                                : Colors.transparent,
                                            borderRadius: BorderRadius.circular(
                                              16,
                                            ),
                                          ),
                                          child: isCurrentChatStreaming && !canSend
                                              ? Container(
                                                  width: 14,
                                                  height: 14,
                                                  decoration: BoxDecoration(
                                                    color: const Color(
                                                      0xFF1F2329,
                                                    ),
                                                    borderRadius:
                                                        BorderRadius.circular(
                                                          2,
                                                        ),
                                                  ),
                                                )
                                              : Icon(
                                                  Icons.arrow_upward_rounded,
                                                  size: 20,
                                                  color: canSend
                                                      ? Colors.white
                                                      : const Color(0xFF8F959E),
                                                ),
                                        ),
                                      ),
                                  ],
                                ),
                              ),
                          ],
                        ),

                        // ─── Mode + model toolbar ───
                        if (!_isListening)
                          Padding(
                            padding: const EdgeInsets.only(
                              left: 8,
                              right: 8,
                              bottom: 4,
                            ),
                            child: Row(
                              crossAxisAlignment: CrossAxisAlignment.center,
                              children: [
                                // Mode Popup
                                PopupMenuButton<String>(
                                  initialValue: chatState.currentChat?.cascadeMode ?? 'code',
                                  onSelected: (val) => chatState.selectCascadeMode(val),
                                  color: Colors.white,
                                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                                  offset: const Offset(0, -180),
                                  itemBuilder: (ctx) => _kCascadeModeOptions.map((m) {
                                    final isSel = (chatState.currentChat?.cascadeMode ?? 'code') == m.id;
                                    return PopupMenuItem<String>(
                                      value: m.id,
                                      child: Text(m.label, style: TextStyle(color: isSel ? colorScheme.primary : Colors.black87, fontWeight: isSel ? FontWeight.w600 : FontWeight.normal)),
                                    );
                                  }).toList(),
                                  child: _buildCompactToolButton(
                                    icon: Icons.api_rounded,
                                    label: _kCascadeModeOptions.firstWhere((e) => e.id == (chatState.currentChat?.cascadeMode ?? 'code'), orElse: () => _kCascadeModeOptions.first).label,
                                    color: colorScheme,
                                  ),
                                ),
                                const SizedBox(width: 8),

                                // Workdir Pill
                                GestureDetector(
                                  onTap: () {
                                    showModalBottomSheet(
                                      context: context,
                                      isScrollControlled: true,
                                      backgroundColor: Colors.transparent,
                                      builder: (_) => WorkdirPickerSheet(
                                        isLocked: chatState.currentMessages.any((m) => m.role == 'user'),
                                      ),
                                    );
                                  },
                                  child: _buildCompactToolButton(
                                    icon: Icons.folder_open_rounded,
                                    label: chatState.workdir != null ? chatState.workdir!.split('/').last : '默认目录',
                                    color: colorScheme,
                                    isHighlighted: chatState.artifactsMode,
                                    hasLock: chatState.currentMessages.any((m) => m.role == 'user'),
                                  ),
                                ),
                                const Spacer(),

                                // Model Picker
                                GestureDetector(
                                  onTap: () =>
                                      _showModelPicker(context, chatState),
                                  child: Container(
                                    padding: const EdgeInsets.symmetric(
                                      horizontal: 10,
                                      vertical: 5,
                                    ),
                                    decoration: BoxDecoration(
                                      color: const Color(
                                        0xFFE8E9EB,
                                      ).withValues(alpha: 0.6),
                                      borderRadius: BorderRadius.circular(14),
                                    ),
                                    child: Row(
                                      mainAxisSize: MainAxisSize.min,
                                      children: [
                                        const Icon(
                                          Icons.auto_awesome,
                                          size: 14,
                                          color: Color(0xFF64748B),
                                        ),
                                        const SizedBox(width: 4),
                                        ConstrainedBox(
                                          constraints: const BoxConstraints(
                                            maxWidth: 120,
                                          ),
                                          child: Text(
                                            _selectedModelDisplayName(
                                              chatState,
                                            ),
                                            maxLines: 1,
                                            overflow: TextOverflow.ellipsis,
                                            style: const TextStyle(
                                              fontSize: 12,
                                              color: Color(0xFF475569),
                                              fontWeight: FontWeight.w500,
                                            ),
                                          ),
                                        ),
                                        const SizedBox(width: 2),
                                        const Icon(
                                          Icons.expand_more,
                                          size: 14,
                                          color: Color(0xFF94A3B8),
                                        ),
                                      ],
                                    ),
                                  ),
                                ),
                              ],
                            ),
                          ),

                        // Expanded listening UI (Audio Bars & Stop/Send controls)
                        if (_isListening)
                          Padding(
                            padding: const EdgeInsets.only(
                              left: 12,
                              right: 6,
                              bottom: 6,
                              top: 0,
                            ),
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Row(
                                  children: [
                                    // Audio Bars
                                    Expanded(
                                      child: ClipRect(
                                        child: Text(
                                          '||||||||||||||||||||||||||||||||||||||||||||||||||||||',
                                          style: TextStyle(
                                            color: Colors.grey[400],
                                            fontSize: 14,
                                            letterSpacing: 2,
                                            fontWeight: FontWeight.w900,
                                          ),
                                          maxLines: 1,
                                          overflow: TextOverflow.clip,
                                        ),
                                      ),
                                    ),
                                    // Stop button
                                    GestureDetector(
                                      onTap: _toggleListening,
                                      child: Container(
                                        width: 32,
                                        height: 32,
                                        margin: const EdgeInsets.only(right: 8),
                                        alignment: Alignment.center,
                                        child: const Icon(
                                          Icons.stop_circle_outlined,
                                          size: 30,
                                          color: Color(0xFF1F2329),
                                        ),
                                      ),
                                    ),
                                    // Send button
                                    GestureDetector(
                                      onTap: _send,
                                      child: Container(
                                        width: 32,
                                        height: 32,
                                        alignment: Alignment.center,
                                        decoration: const BoxDecoration(
                                          color: Color(0xFF8F959E),
                                          shape: BoxShape.circle,
                                        ),
                                        child: const Icon(
                                          Icons.arrow_upward_rounded,
                                          size: 20,
                                          color: Colors.white,
                                        ),
                                      ),
                                    ),
                                  ],
                                ),
                              ],
                            ),
                          ),
                      ],
                    ),
                  ),
                ),
              ],
            ),
          ),
        );
      },
    );
  }

  Widget _buildCompactToolButton({required IconData icon, required String label, required ColorScheme color, bool isHighlighted = false, bool hasLock = false}) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      decoration: BoxDecoration(
        color: isHighlighted ? color.primary.withValues(alpha: 0.15) : const Color(0xFFE8E9EB).withValues(alpha: 0.6),
        border: Border.all(color: isHighlighted ? color.primary.withValues(alpha: 0.45) : Colors.transparent, width: 1),
        borderRadius: BorderRadius.circular(14),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, size: 14, color: isHighlighted ? color.primary : const Color(0xFF475569)),
          const SizedBox(width: 4),
          ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 80),
            child: Text(
              label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 12, color: isHighlighted ? color.primary : const Color(0xFF475569), fontWeight: FontWeight.w500),
            ),
          ),
          if (hasLock) ...[
            const SizedBox(width: 4),
            Icon(Icons.lock_outline, size: 12, color: color.secondary.withValues(alpha: 0.6)),
          ],
        ],
      ),
    );
  }
}
