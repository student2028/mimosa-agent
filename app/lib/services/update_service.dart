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

  static int _parseBuildNumber(dynamic value) {
    if (value is int) return value;
    if (value is num) return value.toInt();
    if (value is String) return int.tryParse(value.trim()) ?? 0;
    return 0;
  }

  Future<void> checkForUpdates(
    BuildContext context, {
    bool silent = true,
    String? backendUrl,
    String? authToken,
  }) async {
    try {
      if (!Platform.isAndroid) {
        if (!silent && context.mounted) {
          _showToast(context, 'OTA 仅支持 Android；当前设备无法通过应用内安装 APK');
        }
        return;
      }

      final result = await _api.checkAppUpdate(
        backendUrl: backendUrl,
        authToken: authToken,
      );
      final updateData = result.data;
      final checkError = result.error;
      final packageInfo = await PackageInfo.fromPlatform();
      final currentBuildNumber = _parseBuildNumber(packageInfo.buildNumber);

      if (checkError != null) {
        if (!silent && context.mounted) {
          _showToast(context, checkError);
        }
        return;
      }
      if (updateData == null) {
        if (!silent && context.mounted) {
          _showToast(context, '检查更新失败');
        }
        return;
      }

      final serverApkBuild = _parseBuildNumber(updateData['build_number']);
      final serverConfiguredBuild = _parseBuildNumber(
        updateData['configured_build_number'] ?? updateData['build_number'],
      );
      // Legacy servers omit apk_available; treat as downloadable when build_number is set.
      final bool apkAvailable = updateData.containsKey('apk_available')
          ? updateData['apk_available'] == true
          : serverApkBuild > 0;
      final serverVersion = updateData['version']?.toString() ?? '';
      final changelog = updateData['changelog']?.toString() ?? '无更新日志';

      if (serverApkBuild > currentBuildNumber) {
        if (!apkAvailable) {
          if (!silent && context.mounted) {
            _showToast(
              context,
              '服务器登记 build $serverConfiguredBuild，但暂无可下载 APK（本机 build $currentBuildNumber）',
            );
          }
          return;
        }
        if (context.mounted) {
          showDialog(
            context: context,
            barrierDismissible: false,
            builder: (ctx) => UpdateDialog(
              version: serverVersion,
              changelog: changelog,
              onUpdateExpected: () => _downloadAndInstall(
                ctx,
                backendUrl: backendUrl,
                authToken: authToken,
              ),
            ),
          );
        }
        return;
      }

      if (serverConfiguredBuild > currentBuildNumber) {
        final msg = apkAvailable
            ? '服务器已登记 build $serverConfiguredBuild，但可下载 APK 仍为 build $serverApkBuild。'
                '请在服务器执行: cd app && flutter build apk --release'
            : '服务器已登记 build $serverConfiguredBuild，但未找到可下载 APK。'
                '请在服务器执行: cd app && flutter build apk --release';
        if (!silent && context.mounted) {
          _showToast(
            context,
            '$msg（本机 build $currentBuildNumber）',
          );
        }
        return;
      }

      if (!silent && context.mounted) {
        _showToast(
          context,
          '已经是最新版本（本机 build $currentBuildNumber，'
          '服务器 APK build $serverApkBuild，登记 build $serverConfiguredBuild）',
        );
      }
    } catch (e) {
      if (!silent && context.mounted) {
        _showToast(context, '检查更新失败: $e');
      }
    }
  }

  Future<void> _downloadAndInstall(
    BuildContext context, {
    String? backendUrl,
    String? authToken,
  }) async {
    final dio = Dio();
    try {
      final downloadUrl = await _api.getAppDownloadUrl(backendUrl: backendUrl);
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

      final authHeaders = authToken != null && authToken.isNotEmpty
          ? {'Authorization': 'Bearer ${authToken.trim()}'}
          : await _api.getAuthHeaders();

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
