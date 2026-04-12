import 'package:flutter/material.dart';

class UpdateDialog extends StatelessWidget {
  final String version;
  final String changelog;
  final VoidCallback onUpdateExpected;

  const UpdateDialog({
    super.key,
    required this.version,
    required this.changelog,
    required this.onUpdateExpected,
  });

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: Text('发现新版本 V$version'),
      content: SingleChildScrollView(
        child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: [
              const Text(
                '更新日志:',
                style: TextStyle(fontWeight: FontWeight.bold),
              ),
              const SizedBox(height: 8),
              Text(changelog),
            ]),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('稍后再说', style: TextStyle(color: Colors.grey)),
        ),
        ElevatedButton(
          onPressed: () {
            Navigator.pop(context); // Close the dialog
            onUpdateExpected();     // Initiate the download routine
          },
          child: const Text('立即更新'),
        ),
      ],
    );
  }
}
