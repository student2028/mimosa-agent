import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mimosa_app/states/chat_state.dart';
import 'package:mimosa_app/states/settings_state.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  group('ChatState Tests', () {
    test(
      'Initialization loads empty history and creates no chats by default',
      () async {
        final chatState = ChatState();
        // wait for _init async completion
        await Future.delayed(Duration(milliseconds: 100));

        expect(chatState.chatHistory.isEmpty, true);
        expect(chatState.currentChatId, null);
      },
    );

    test('createNewChat adds a new chat session to history', () async {
      final chatState = ChatState();
      await chatState.createNewChat();

      expect(chatState.chatHistory.length, 1);
      expect(chatState.currentChatId, isNotNull);
      expect(chatState.chatHistory.first.title, 'New chat');
    });

    test('deleteChat removes chat session', () async {
      final chatState = ChatState();
      await chatState.createNewChat();
      final id = chatState.currentChatId!;

      await chatState.deleteChat(id);
      expect(chatState.chatHistory.isEmpty, true);
      expect(chatState.currentChatId, null);
    });
  });

  group('SettingsState Tests', () {
    test('Initialization loads defaults', () async {
      final state = SettingsState();
      await Future.delayed(Duration(milliseconds: 50));
      expect(state.backendUrl, SettingsState.defaultBackendUrl);
      expect(state.authToken, SettingsState.defaultAuthToken);
      expect(state.envContent, '');
      expect(state.envExists, false);
    });

    test('saveSettings updates the url', () async {
      final state = SettingsState();
      await Future.delayed(Duration(milliseconds: 50));
      await state.saveSettings('rules', '{}', 'http://127.0.0.1:9000');
      expect(state.backendUrl, 'http://127.0.0.1:9000');
      expect(state.rules, 'rules');
    });
  });
}
