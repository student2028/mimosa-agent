import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mimosa_app/screens/settings_screen.dart';
import 'package:mimosa_app/states/settings_state.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  testWidgets('Settings screen shows General and Env tabs', (
    WidgetTester tester,
  ) async {
    await tester.pumpWidget(
      ChangeNotifierProvider(
        create: (_) => SettingsState(),
        child: const MaterialApp(home: SettingsScreen()),
      ),
    );

    await tester.pump();
    await tester.pump(const Duration(milliseconds: 200));
    await tester.pumpAndSettle();

    expect(find.text('General'), findsOneWidget);
    expect(find.text('Env'), findsOneWidget);

    await tester.tap(find.text('Env'));
    await tester.pumpAndSettle();

    expect(find.text('.env 配置'), findsOneWidget);
    expect(find.text('保存并热重载'), findsOneWidget);
  });
}
