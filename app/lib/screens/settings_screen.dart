import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:package_info_plus/package_info_plus.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../states/settings_state.dart';
import '../services/update_service.dart';
import '../widgets/wechat_login_sheet.dart';

class SettingsScreen extends StatefulWidget {
  const SettingsScreen({super.key});

  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen>
    with SingleTickerProviderStateMixin {
  final _rulesController = TextEditingController();
  final _mcpController = TextEditingController();
  final _backendController = TextEditingController();
  final _tokenController = TextEditingController();
  final _envController = TextEditingController();
  bool _controllersInitialized = false;
  late final TabController _tabController;
  bool _isSavingEnv = false;
  bool _isReloadingEnv = false;
  String _appVersionLabel = '';

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 2, vsync: this)
      ..addListener(() {
        if (mounted) setState(() {});
      });
    WidgetsBinding.instance.addPostFrameCallback((_) {
      context.read<SettingsState>().reload();
      _loadAppVersionLabel();
    });
  }

  Future<void> _checkForUpdatesFromForm() async {
    final url = _backendController.text.trim();
    final token = _tokenController.text.trim();
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('mimosa:backend-url', url);
    await prefs.setString('mimosa:auth-token', token);
    if (!mounted) return;
    await UpdateService().checkForUpdates(
      context,
      silent: false,
      backendUrl: url,
      authToken: token,
    );
  }

  Future<void> _loadAppVersionLabel() async {
    final info = await PackageInfo.fromPlatform();
    if (!mounted) return;
    setState(() {
      _appVersionLabel =
          '${info.version}+${info.buildNumber}';
    });
  }

  @override
  void dispose() {
    _tabController.dispose();
    _rulesController.dispose();
    _mcpController.dispose();
    _backendController.dispose();
    _tokenController.dispose();
    _envController.dispose();
    super.dispose();
  }

  void _syncControllersFromState(SettingsState state) {
    if (!_controllersInitialized && state.isLoaded) {
      _rulesController.text = state.rules;
      _mcpController.text = _formatJson(state.mcpConfig);
      _backendController.text = state.backendUrl;
      _tokenController.text = state.authToken;
      _envController.text = state.envContent;
      _controllersInitialized = true;
    }
  }

  String _formatJson(String raw) {
    try {
      final parsed = jsonDecode(raw);
      return const JsonEncoder.withIndent('  ').convert(parsed);
    } catch (_) {
      return raw;
    }
  }

  Future<void> _saveSettings() async {
    final ok = await context.read<SettingsState>().saveSettings(
      _rulesController.text,
      _mcpController.text,
      _backendController.text,
      newAuthToken: _tokenController.text,
    );
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(ok ? '设置已保存并同步到服务器' : '已保存到本地（服务器同步失败）')),
    );
    Navigator.pop(context);
  }

  Future<void> _reloadEnv() async {
    setState(() => _isReloadingEnv = true);
    final status = await context.read<SettingsState>().reloadEnvConfig();
    if (!mounted) return;
    _envController.text = context.read<SettingsState>().envContent;
    setState(() => _isReloadingEnv = false);
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(status)));
  }

  Future<void> _saveEnv() async {
    setState(() => _isSavingEnv = true);
    final status = await context.read<SettingsState>().saveEnv(
      _envController.text,
    );
    if (!mounted) return;
    setState(() => _isSavingEnv = false);
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(status)));
  }

  Widget _buildGeneralTab(BuildContext context, SettingsState state) {
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 16, 16, 24),
      children: [
        _SectionHeader(icon: Icons.dns_rounded, title: '服务器'),
        const SizedBox(height: 8),
        _SettingsTile(
          label: '后端地址',
          child: _StyledInput(
            controller: _backendController,
            hint: 'http://192.168.x.x:8000',
            icon: Icons.link_rounded,
          ),
        ),
        const SizedBox(height: 12),
        _SettingsTile(
          label: '认证令牌',
          subtitle: '服务器 Bearer Token（.cortex/auth_token）',
          child: _StyledInput(
            controller: _tokenController,
            hint: '粘贴服务器的 auth token',
            icon: Icons.key_rounded,
            mono: true,
          ),
        ),
        const SizedBox(height: 12),
        _SettingsTile(
          label: '微信 Channel 登录',
          subtitle: '获取授权链接，并在微信中完成 Channel 授权登录',
          child: SizedBox(
            width: double.infinity,
            height: 48,
            child: OutlinedButton.icon(
              onPressed: () {
                showWeChatLoginSheet(context);
              },
              icon: const Icon(Icons.link_rounded, size: 22),
              label: const Text('获取微信登录链接'),
            ),
          ),
        ),
        const SizedBox(height: 20),
        _SectionHeader(icon: Icons.rule_rounded, title: '系统规则'),
        const SizedBox(height: 8),
        _SettingsTile(
          label: '全局 Prompt',
          subtitle: '每次对话都会附带的系统指令',
          child: _StyledInput(
            controller: _rulesController,
            hint: '请用中文回答我...',
            maxLines: 5,
          ),
        ),
        const SizedBox(height: 20),
        _SectionHeader(
          icon: Icons.integration_instructions_rounded,
          title: 'MCP 工具',
        ),
        const SizedBox(height: 8),
        _SettingsTile(
          label: 'MCP 配置',
          subtitle: 'JSON 格式的 MCP Server 配置',
          child: _StyledInput(
            controller: _mcpController,
            hint: '{"mcpServers": {}}',
            maxLines: 10,
            mono: true,
          ),
        ),
        const SizedBox(height: 20),
        _SectionHeader(icon: Icons.system_update_rounded, title: '应用更新'),
        const SizedBox(height: 8),
        _SettingsTile(
          label: '检查更新',
          subtitle: _appVersionLabel.isEmpty
              ? '从当前后端地址拉取 OTA（需认证令牌）'
              : '当前安装：$_appVersionLabel · 从后端拉取 APK',
          child: SizedBox(
            width: double.infinity,
            height: 48,
            child: OutlinedButton.icon(
              onPressed: _checkForUpdatesFromForm,
              icon: const Icon(Icons.refresh_rounded, size: 20),
              label: const Text('立即检查更新'),
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildEnvTab(BuildContext context, SettingsState state) {
    final colorScheme = Theme.of(context).colorScheme;
    final statusText = state.envStatus.isNotEmpty
        ? state.envStatus
        : (state.envExists ? '已从 .env 加载' : '.env 不存在，保存时会自动创建');

    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 16, 16, 24),
      children: [
        _SectionHeader(icon: Icons.settings_applications_rounded, title: 'Env'),
        const SizedBox(height: 8),
        _SettingsTile(
          label: '.env 配置',
          subtitle: '直接编辑服务端项目根目录下的 .env 原文内容',
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              _StyledInput(
                controller: _envController,
                hint: 'ACTIVE_PROVIDER=volcengine',
                maxLines: 18,
                mono: true,
              ),
              const SizedBox(height: 10),
              Text(
                statusText,
                style: TextStyle(color: colorScheme.secondary, fontSize: 12),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _buildBottomActionBar(BuildContext context) {
    final colorScheme = Theme.of(context).colorScheme;
    final isEnvTab = _tabController.index == 1;

    return Container(
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
      decoration: BoxDecoration(
        color: colorScheme.surface,
        border: Border(top: BorderSide(color: colorScheme.outline, width: 0.5)),
      ),
      child: SafeArea(
        top: false,
        child: isEnvTab
            ? Row(
                children: [
                  Expanded(
                    child: SizedBox(
                      height: 48,
                      child: OutlinedButton.icon(
                        onPressed: _isReloadingEnv ? null : _reloadEnv,
                        icon: Icon(
                          _isReloadingEnv
                              ? Icons.hourglass_top_rounded
                              : Icons.refresh_rounded,
                        ),
                        label: Text(_isReloadingEnv ? '重新加载中' : '重新加载'),
                      ),
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: SizedBox(
                      height: 48,
                      child: ElevatedButton(
                        onPressed: _isSavingEnv ? null : _saveEnv,
                        child: Text(_isSavingEnv ? '保存中' : '保存并热重载'),
                      ),
                    ),
                  ),
                ],
              )
            : SizedBox(
                width: double.infinity,
                height: 48,
                child: ElevatedButton(
                  onPressed: _saveSettings,
                  child: const Text('保存设置'),
                ),
              ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colorScheme = theme.colorScheme;

    return Scaffold(
      appBar: AppBar(
        title: const Text('设置'),
        bottom: TabBar(
          controller: _tabController,
          tabs: const [
            Tab(text: 'General'),
            Tab(text: 'Env'),
          ],
        ),
      ),
      body: Consumer<SettingsState>(
        builder: (context, state, _) {
          if (!state.isLoaded) {
            return Center(
              child: CircularProgressIndicator(color: colorScheme.primary),
            );
          }
          _syncControllersFromState(state);
          return Column(
            children: [
              Expanded(
                child: TabBarView(
                  controller: _tabController,
                  children: [
                    _buildGeneralTab(context, state),
                    _buildEnvTab(context, state),
                  ],
                ),
              ),
              _buildBottomActionBar(context),
            ],
          );
        },
      ),
    );
  }
}

class _SectionHeader extends StatelessWidget {
  final IconData icon;
  final String title;
  const _SectionHeader({required this.icon, required this.title});

  @override
  Widget build(BuildContext context) {
    final colorScheme = Theme.of(context).colorScheme;
    return Row(
      children: [
        Container(
          width: 28,
          height: 28,
          decoration: BoxDecoration(
            color: colorScheme.primary.withValues(alpha: 0.08),
            borderRadius: BorderRadius.circular(8),
          ),
          child: Icon(icon, size: 16, color: colorScheme.primary),
        ),
        const SizedBox(width: 10),
        Text(
          title,
          style: TextStyle(
            fontSize: 16,
            fontWeight: FontWeight.w600,
            color: colorScheme.onSurface,
          ),
        ),
      ],
    );
  }
}

class _SettingsTile extends StatelessWidget {
  final String label;
  final String? subtitle;
  final Widget child;
  const _SettingsTile({
    required this.label,
    this.subtitle,
    required this.child,
  });

  @override
  Widget build(BuildContext context) {
    final colorScheme = Theme.of(context).colorScheme;
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: colorScheme.surface,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: const Color(0xFFE8E9EB), width: 0.5),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: 0.02),
            blurRadius: 8,
            offset: const Offset(0, 2),
          ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            label,
            style: TextStyle(
              color: colorScheme.onSurface,
              fontSize: 14,
              fontWeight: FontWeight.w600,
            ),
          ),
          if (subtitle != null)
            Padding(
              padding: const EdgeInsets.only(top: 2),
              child: Text(
                subtitle!,
                style: TextStyle(color: colorScheme.secondary, fontSize: 12),
              ),
            ),
          const SizedBox(height: 10),
          child,
        ],
      ),
    );
  }
}

class _StyledInput extends StatelessWidget {
  final TextEditingController controller;
  final String hint;
  final int maxLines;
  final bool mono;
  final IconData? icon;

  const _StyledInput({
    required this.controller,
    required this.hint,
    this.maxLines = 1,
    this.mono = false,
    this.icon,
  });

  @override
  Widget build(BuildContext context) {
    final colorScheme = Theme.of(context).colorScheme;
    return TextField(
      controller: controller,
      maxLines: maxLines,
      style: TextStyle(
        color: colorScheme.onSurface,
        fontSize: mono ? 13 : 14,
        fontFamily: mono ? 'monospace' : null,
        height: 1.5,
      ),
      decoration: InputDecoration(
        hintText: hint,
        prefixIcon: icon != null
            ? Icon(icon, size: 18, color: colorScheme.secondary)
            : null,
        filled: true,
        fillColor: const Color(0xFFF5F6F7),
        contentPadding: EdgeInsets.symmetric(
          horizontal: icon != null ? 4 : 14,
          vertical: maxLines > 1 ? 12 : 0,
        ),
        border: OutlineInputBorder(
          borderRadius: BorderRadius.circular(10),
          borderSide: BorderSide.none,
        ),
        enabledBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(10),
          borderSide: BorderSide.none,
        ),
        focusedBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(10),
          borderSide: BorderSide(color: colorScheme.primary, width: 1.5),
        ),
      ),
    );
  }
}
