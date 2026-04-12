import 'dart:io';
import 'package:flutter/material.dart';
import 'package:dio/dio.dart';
import 'package:path_provider/path_provider.dart';
import 'package:open_filex/open_filex.dart';
import 'package:package_info_plus/package_info_plus.dart';
import 'api_service.dart';
import '../widgets/update_dialog.dart';

class UpdateService {
  final ApiService _api = ApiService();

  Future<void> checkForUpdates(BuildContext context, {bool silent = true}) async {
    try {
      final updateData = await _api.checkAppUpdate();
      if (updateData == null) {
        if (!silent) _showToast(context, '已经是最新版本');
        return;
      }

      final serverBuildNumber = updateData['build_number'] as int? ?? 0;
      final serverVersion = updateData['version'] as String? ?? '';
      final changelog = updateData['changelog'] as String? ?? '无更新日志';

      final packageInfo = await PackageInfo.fromPlatform();
      final currentBuildNumber = int.tryParse(packageInfo.buildNumber) ?? 0;

      if (serverBuildNumber > currentBuildNumber) {
        // Show update dialog
        if (context.mounted) {
          showDialog(
            context: context,
            barrierDismissible: false,
            builder: (ctx) => UpdateDialog(
              version: serverVersion,
              changelog: changelog,
              onUpdateExpected: () => _downloadAndInstall(ctx),
            ),
          );
        }
      } else {
        if (!silent) _showToast(context, '已经是最新版本');
      }
    } catch (e) {
      if (!silent) _showToast(context, '检查更新失败: $e');
    }
  }

  Future<void> _downloadAndInstall(BuildContext context) async {
    final dio = Dio();
    try {
      final downloadUrl = await _api.getAppDownloadUrl();
      final tempDir = await getTemporaryDirectory();
      final savePath = '${tempDir.path}/app-release.apk';

      // Delete old file if exists
      final file = File(savePath);
      if (await file.exists()) {
        await file.delete();
      }

      ValueNotifier<double> progressNotifier = ValueNotifier(0.0);

      // We show a simple progress dialog
      if (context.mounted) {
        showDialog(
          context: context,
          barrierDismissible: false,
          builder: (ctx) => ValueListenableBuilder<double>(
            valueListenable: progressNotifier,
            builder: (context, progress, _) {
              return AlertDialog(
                title: const Text('正在下载更新...'),
                content: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    LinearProgressIndicator(value: progress),
                    const SizedBox(height: 10),
                    Text('${(progress * 100).toStringAsFixed(1)}%'),
                  ],
                ),
              );
            },
          ),
        );
      }

      final authHeaders = await _api.getAuthHeaders();

      await dio.download(
        downloadUrl,
        savePath,
        options: Options(headers: authHeaders),
        onReceiveProgress: (received, total) {
          if (total != -1) {
            progressNotifier.value = received / total;
          }
        },
      );

      // Close progress dialog
      if (context.mounted) Navigator.pop(context);

      // Open APK to trigger install
      final result = await OpenFilex.open(savePath);
      if (result.type != ResultType.done) {
        if (context.mounted) {
          _showToast(context, '安装失败: ${result.message}');
        }
      }
    } catch (e) {
      if (context.mounted) {
        Navigator.pop(context); // Close progress dialog on error
        _showToast(context, '下载失败: $e');
      }
    }
  }

  void _showToast(BuildContext context, String message) {
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(message)),
    );
  }
}
