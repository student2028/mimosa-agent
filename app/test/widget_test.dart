import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';

import 'package:mimosa_app/main.dart';
import 'package:mimosa_app/widgets/composer_input.dart';
import 'package:mimosa_app/states/agent_state.dart';
import 'package:mimosa_app/states/chat_state.dart';
import 'package:mimosa_app/states/settings_state.dart';
import 'package:mimosa_app/states/schedule_state.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  testWidgets('MimosaApp mounts and displays Home Screen', (
    WidgetTester tester,
  ) async {
    await tester.pumpWidget(
      MultiProvider(
        providers: [
          ChangeNotifierProvider(create: (_) => ChatState()),
          ChangeNotifierProvider(create: (_) => SettingsState()),
          ChangeNotifierProvider(create: (_) => AgentState()),
          ChangeNotifierProvider(create: (_) => ScheduleState()),
        ],
        child: const MimosaApp(),
      ),
    );

    // Give asynchronous init tasks a moment (like SharedPreferences)
    await tester.pumpAndSettle();

    // Verify AppBar title
    expect(find.text('Mimosa'), findsOneWidget);
    expect(find.text('新对话'), findsOneWidget);

    // Check for standard UI components without requiring interactions
    expect(find.byType(ComposerInput), findsOneWidget);
    expect(find.byType(TextField), findsOneWidget);
  });
}
