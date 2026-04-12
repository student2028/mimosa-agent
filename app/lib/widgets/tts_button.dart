import 'package:flutter/material.dart';
import 'package:just_audio/just_audio.dart';
import '../services/api_service.dart';

class TtsButton extends StatefulWidget {
  final String text;

  const TtsButton({super.key, required this.text});

  @override
  State<TtsButton> createState() => _TtsButtonState();
}

class _TtsButtonState extends State<TtsButton> {
  final ApiService _api = ApiService();
  final AudioPlayer _player = AudioPlayer();
  bool _isLoading = false;
  bool _isPlaying = false;

  @override
  void dispose() {
    _player.dispose();
    super.dispose();
  }

  Future<void> _showVoicePicker() async {
    final voices = await _api.fetchVoices();
    if (voices.isEmpty) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('没有可用的语音音色')));
      }
      return;
    }

    if (!mounted) return;
    final theme = Theme.of(context);
    showModalBottomSheet(
      context: context,
      builder: (_) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Padding(
              padding: const EdgeInsets.all(16),
              child: Text(
                '选择朗读音色',
                style: TextStyle(
                  color: theme.colorScheme.onSurface,
                  fontSize: 16,
                  fontWeight: FontWeight.w600,
                ),
              ),
            ),
            const Divider(height: 1),
            ...voices.map(
              (v) => ListTile(
                leading: Icon(
                  Icons.record_voice_over_rounded,
                  color: theme.colorScheme.primary,
                ),
                title: Text(
                  v['name'] as String? ?? 'Unknown',
                  style: TextStyle(color: theme.colorScheme.onSurface),
                ),
                onTap: () {
                  Navigator.pop(context);
                  _playTts(v['voice_id'] as String);
                },
              ),
            ),
            const SizedBox(height: 16),
          ],
        ),
      ),
    );
  }

  Future<void> _playTts(String voiceId) async {
    if (_isLoading) return;

    if (_isPlaying) {
      await _player.stop();
      setState(() => _isPlaying = false);
      return;
    }

    setState(() => _isLoading = true);

    try {
      final baseUrl = await _api.getTtsUrl();
      final streamUrl = baseUrl.replaceFirst('/v1/tts', '/v1/tts/stream');
      final text = widget.text.length > 2000
          ? widget.text.substring(0, 2000)
          : widget.text;
      final uri = Uri.parse(
        streamUrl,
      ).replace(queryParameters: {'voice_id': voiceId, 'text': text});

      await _player.setUrl(uri.toString());

      _player.playerStateStream.listen((state) {
        if (state.processingState == ProcessingState.completed) {
          if (mounted) setState(() => _isPlaying = false);
        }
      });

      setState(() {
        _isLoading = false;
        _isPlaying = true;
      });

      await _player.play();
    } catch (e) {
      setState(() {
        _isLoading = false;
        _isPlaying = false;
      });
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text('播放失败: $e')));
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final colorScheme = Theme.of(context).colorScheme;
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: _isLoading
            ? null
            : (_isPlaying
                  ? () async {
                      await _player.stop();
                      setState(() => _isPlaying = false);
                    }
                  : _showVoicePicker),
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
              _isLoading
                  ? SizedBox(
                      width: 14,
                      height: 14,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        valueColor: AlwaysStoppedAnimation(colorScheme.primary),
                      ),
                    )
                  : Icon(
                      _isPlaying ? Icons.stop_rounded : Icons.volume_up_rounded,
                      size: 14,
                      color: _isPlaying
                          ? colorScheme.primary
                          : const Color(0xFF8F959E),
                    ),
              const SizedBox(width: 4),
              Text(
                _isPlaying ? '停止' : '朗读',
                style: TextStyle(
                  color: _isPlaying
                      ? colorScheme.primary
                      : const Color(0xFF8F959E),
                  fontSize: 12,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
