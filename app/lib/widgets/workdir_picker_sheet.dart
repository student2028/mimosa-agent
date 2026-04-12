import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../states/chat_state.dart';
import '../services/api_service.dart';

class WorkdirPickerSheet extends StatefulWidget {
  final bool isLocked;
  const WorkdirPickerSheet({super.key, this.isLocked = false});

  @override
  State<WorkdirPickerSheet> createState() => _WorkdirPickerSheetState();
}

class _WorkdirPickerSheetState extends State<WorkdirPickerSheet> {
  bool _isBrowsing = false;
  String _currentPath = '';
  List<dynamic> _directories = [];
  bool _isLoading = false;

  @override
  void initState() {
    super.initState();
    final chatState = context.read<ChatState>();
    _currentPath = chatState.workdir ?? '';
  }

  Future<void> _fetchDir(String path) async {
    setState(() {
      _isLoading = true;
    });
    try {
      final res = await context.read<ChatState>().browseDir(path);
      if (res != null && mounted) {
        setState(() {
          _currentPath = (res['current'] as String?) ?? '/';
          _directories = res['dirs'] as List<dynamic>? ?? [];
        });
      }
    } catch (e) {
      debugPrint('Error fetching dir: $e');
    } finally {
      if (mounted) {
        setState(() {
          _isLoading = false;
        });
      }
    }
  }

  void _startBrowsing() {
    if (widget.isLocked) return;
    setState(() {
      _isBrowsing = true;
    });
    _fetchDir(_currentPath);
  }

  void _confirmSelection() {
    if (!widget.isLocked) {
      context.read<ChatState>().setWorkdir(_currentPath);
    }
    Navigator.of(context).pop();
  }

  Future<void> _showCreateDirDialog() async {
    final controller = TextEditingController();
    final name = await showDialog<String>(
      context: context,
      builder: (ctx) {
        return AlertDialog(
          title: const Text('新建文件夹', style: TextStyle(fontSize: 16)),
          content: TextField(
            controller: controller,
            autofocus: true,
            decoration: const InputDecoration(
              hintText: '请输入文件夹名称',
              isDense: true,
            ),
          ),
          actions: [
            TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('取消')),
            TextButton(onPressed: () => Navigator.pop(ctx, controller.text), child: const Text('创建')),
          ],
        );
      },
    );
    if (name != null && name.trim().isNotEmpty) {
      setState(() => _isLoading = true);
      final success = await ApiService().createDir(_currentPath, name.trim());
      if (success && mounted) {
        _fetchDir(_currentPath);
      } else if (mounted) {
        setState(() => _isLoading = false);
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('创建失败，缺少权限或目录已存在')),
        );
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      height: _isBrowsing ? MediaQuery.of(context).size.height * 0.85 : null,
      padding: EdgeInsets.only(
        bottom: MediaQuery.of(context).viewInsets.bottom,
      ),
      constraints: BoxConstraints(
        maxHeight: MediaQuery.of(context).size.height * 0.85,
      ),
      decoration: const BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
      child: SafeArea(
        child: Column(
          mainAxisSize: _isBrowsing ? MainAxisSize.max : MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            // Handle bar
            Center(
              child: Container(
                width: 36,
                height: 4,
                margin: const EdgeInsets.symmetric(vertical: 10),
                decoration: BoxDecoration(
                  color: Colors.grey[300],
                  borderRadius: BorderRadius.circular(2),
                ),
              ),
            ),
            if (!_isBrowsing) _buildInfoView(context),
            if (_isBrowsing) Expanded(child: _buildBrowseView(context)),
          ],
        ),
      ),
    );
  }

  Widget _buildInfoView(BuildContext context) {
    final chatState = context.watch<ChatState>();
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;
    final currentDir = chatState.workdir ?? '未选择工作目录';
    final isLocked = widget.isLocked;

    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 10),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(Icons.folder_open_rounded, color: colorScheme.primary, size: 24),
              const SizedBox(width: 8),
              const Text(
                '项目环境配置',
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w600),
              ),
            ],
          ),
          const SizedBox(height: 8),
          const Text(
            '所有工具执行都将被限制在此目录下，以防系统级破坏。在带有消息会话中不允许更改工作目录。',
            style: TextStyle(color: Color(0xFF8F959E), fontSize: 13),
          ),
          const SizedBox(height: 20),
          
          Text(
            '当前工作目录',
            style: TextStyle(color: colorScheme.onSurface, fontSize: 14, fontWeight: FontWeight.w500),
          ),
          const SizedBox(height: 8),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
            decoration: BoxDecoration(
              color: const Color(0xFFF7F8FA),
              borderRadius: BorderRadius.circular(8),
              border: Border.all(color: const Color(0xFFE8E9EB)),
            ),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    currentDir,
                    style: const TextStyle(fontFamily: 'monospace', fontSize: 13),
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
                if (!isLocked)
                  GestureDetector(
                    onTap: _startBrowsing,
                    child: Text(
                      '更改',
                      style: TextStyle(color: colorScheme.primary, fontSize: 14, fontWeight: FontWeight.w500),
                    ),
                  ),
              ],
            ),
          ),
          const SizedBox(height: 24),

          Text(
            '开发模式',
            style: TextStyle(color: colorScheme.onSurface, fontSize: 14, fontWeight: FontWeight.w500),
          ),
          const SizedBox(height: 8),
          Container(
            decoration: BoxDecoration(
              color: Colors.white,
              borderRadius: BorderRadius.circular(8),
              border: Border.all(color: const Color(0xFFE8E9EB)),
            ),
            child: SwitchListTile(
              title: const Text('强制产物留存 (Artifacts)', style: TextStyle(fontSize: 14)),
              subtitle: const Text('一切新建产物(源码/图表)写入 .artifacts 文件夹', style: TextStyle(fontSize: 12)),
              value: chatState.artifactsMode,
              activeColor: colorScheme.primary,
              onChanged: isLocked
                  ? null
                  : (val) {
                      chatState.toggleArtifactsMode(val);
                    },
            ),
          ),
          const SizedBox(height: 24),
          if (isLocked)
            Center(
              child: Text(
                '已有消息记录，工作目录属性已锁定',
                style: TextStyle(color: colorScheme.error, fontSize: 13),
              ),
            ),
        ],
      ),
    );
  }

  Widget _buildBrowseView(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    // Build breadcrumbs
    final parts = _currentPath.split('/').where((p) => p.isNotEmpty).toList();
    List<Widget> breadcrumbs = [];
    String agg = '';
    breadcrumbs.add(
      GestureDetector(
        onTap: () => _fetchDir('/'),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 8),
          child: Text('/', style: TextStyle(color: colorScheme.primary)),
        ),
      ),
    );
    for (int i = 0; i < parts.length; i++) {
      agg += '/${parts[i]}';
      final pathTarget = agg;
      breadcrumbs.add(const Text('/'));
      breadcrumbs.add(
        GestureDetector(
          onTap: () => _fetchDir(pathTarget),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 8),
            child: Text(
              parts[i],
              style: TextStyle(
                color: i == parts.length - 1 ? colorScheme.onSurface : colorScheme.primary,
                fontWeight: i == parts.length - 1 ? FontWeight.w600 : FontWeight.normal,
              ),
            ),
          ),
        ),
      );
    }

    return Column(
      children: [
        // Header
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
          child: Row(
            children: [
              IconButton(
                icon: const Icon(Icons.arrow_back),
                onPressed: () {
                  setState(() => _isBrowsing = false);
                },
              ),
              const Expanded(
                child: Text('选择目录', style: TextStyle(fontSize: 17, fontWeight: FontWeight.w600)),
              ),
              IconButton(
                icon: const Icon(Icons.create_new_folder_outlined),
                tooltip: '新建文件夹',
                onPressed: _showCreateDirDialog,
              ),
              TextButton(
                onPressed: _confirmSelection,
                child: const Text('设定并返回'),
              ),
            ],
          ),
        ),
        const Divider(height: 1),
        // Breadcrumbs
        Container(
          color: const Color(0xFFF7F8FA),
          width: double.infinity,
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
          child: Wrap(
            crossAxisAlignment: WrapCrossAlignment.center,
            children: breadcrumbs,
          ),
        ),
        const Divider(height: 1),
        // Directory list
        Expanded(
          child: _isLoading
              ? const Center(child: CircularProgressIndicator())
              : ListView.builder(
                  itemCount: _directories.length,
                  itemBuilder: (context, index) {
                    final dir = _directories[index];
                    final String name = dir['name']?.toString() ?? 'Unknown';
                    final String dpath = dir['path']?.toString() ?? '';
                    return ListTile(
                      leading: Icon(Icons.folder_rounded, color: colorScheme.secondary),
                      title: Text(name),
                      onTap: () {
                        if (dpath.isNotEmpty) _fetchDir(dpath);
                      },
                    );
                  },
                ),
        ),
      ],
    );
  }
}
