import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:mimosa_app/models/chat_model.dart';
import 'package:mimosa_app/services/api_service.dart';
import 'package:mimosa_app/services/chat_storage.dart';
import 'package:mimosa_app/states/chat_state.dart';
import 'package:shared_preferences/shared_preferences.dart';

class FakeChatStorage extends ChatStorage {
  FakeChatStorage({List<ChatSession>? initialChats})
    : _initialChats = initialChats ?? <ChatSession>[];

  final List<ChatSession> _initialChats;
  List<ChatSession> lastSavedChats = <ChatSession>[];

  @override
  Future<List<ChatSession>> loadChats() async {
    return _initialChats
        .map((chat) => ChatSession.fromJson(chat.toJson()))
        .toList();
  }

  @override
  Future<void> saveChats(List<ChatSession> chats) async {
    lastSavedChats = chats
        .map((chat) => ChatSession.fromJson(chat.toJson()))
        .toList();
  }
}

class FakeApiService extends ApiService {
  FakeApiService({
    this.onSendChatStream,
    this.onResumeCascadeStream,
    this.onCancelCascade,
    this.onGetCascadeStatus,
    this.onFetchCascadeSessions,
    this.onFetchCascadeMessages,
  });

  Future<(Stream<String>, http.Client)> Function({
    required List<Map<String, dynamic>> messages,
    required String model,
    String? cascadeId,
    String? agentId,
    List<String>? allowedTools,
    String? systemPromptAppend,
    String? mode,
    String? workdir,
    bool? artifactsMode,
  })?
  onSendChatStream;

  Future<(Stream<String>, http.Client)> Function(String cascadeId)?
  onResumeCascadeStream;
  Future<bool> Function(String cascadeId)? onCancelCascade;
  Future<Map<String, dynamic>?> Function(String cascadeId)? onGetCascadeStatus;
  Future<List<Map<String, dynamic>>> Function()? onFetchCascadeSessions;
  Future<List<Map<String, dynamic>>> Function(String cascadeId)?
  onFetchCascadeMessages;

  @override
  Future<List<dynamic>> fetchModels() async => <dynamic>[
    <String, dynamic>{'id': 'test-model'},
  ];

  @override
  Future<Map<String, dynamic>> fetchFeishuChats() async => <String, dynamic>{
    'ok': true,
    'data': <dynamic>[],
  };

  @override
  Future<List<dynamic>> fetchTools() async => <dynamic>[];

  @override
  Future<(Stream<String>, http.Client)> sendChatStream({
    required List<Map<String, dynamic>> messages,
    required String model,
    String? cascadeId,
    String? agentId,
    List<String>? allowedTools,
    String? systemPromptAppend,
    String? mode,
    String? workdir,
    bool? artifactsMode,
  }) async {
    final handler = onSendChatStream;
    if (handler != null) {
      return handler(
        messages: messages,
        model: model,
        cascadeId: cascadeId,
        agentId: agentId,
        allowedTools: allowedTools,
        systemPromptAppend: systemPromptAppend,
        mode: mode,
        workdir: workdir,
        artifactsMode: artifactsMode,
      );
    }
    return (const Stream<String>.empty(), http.Client());
  }

  @override
  Future<(Stream<String>, http.Client)> resumeCascadeStream(
    String cascadeId,
  ) async {
    final handler = onResumeCascadeStream;
    if (handler != null) {
      return handler(cascadeId);
    }
    return (const Stream<String>.empty(), http.Client());
  }

  @override
  Future<bool> cancelCascade(String cascadeId) async {
    final handler = onCancelCascade;
    if (handler != null) {
      return handler(cascadeId);
    }
    return true;
  }

  @override
  Future<Map<String, dynamic>?> getCascadeStatus(String cascadeId) async {
    final handler = onGetCascadeStatus;
    if (handler != null) {
      return handler(cascadeId);
    }
    return <String, dynamic>{'status': 'idle'};
  }

  @override
  Future<List<Map<String, dynamic>>> fetchCascadeSessions() async {
    final handler = onFetchCascadeSessions;
    if (handler != null) {
      return handler();
    }
    return <Map<String, dynamic>>[];
  }

  @override
  Future<List<Map<String, dynamic>>> fetchCascadeMessages(
    String cascadeId,
  ) async {
    final handler = onFetchCascadeMessages;
    if (handler != null) {
      return handler(cascadeId);
    }
    return <Map<String, dynamic>>[];
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues(<String, Object>{});
  });

  Future<void> waitUntil(
    bool Function() condition, {
    Duration timeout = const Duration(seconds: 1),
  }) async {
    final stopwatch = Stopwatch()..start();
    while (!condition()) {
      if (stopwatch.elapsed >= timeout) {
        fail('Timed out waiting for condition');
      }
      await Future<void>.delayed(const Duration(milliseconds: 10));
    }
  }

  group('ChatState streaming regression tests', () {
    test(
      'init hydrates current chat from recovered cascade messages',
      () async {
        final storage = FakeChatStorage(
          initialChats: <ChatSession>[
            ChatSession(
              id: 'chat-init',
              title: 'Recovered task',
              messages: <ChatMessageModel>[
                ChatMessageModel(role: 'user', content: 'stale local copy'),
              ],
              cascadeId: 'cid-init',
              createdAt: 1,
              updatedAt: 1,
            ),
          ],
        );
        final api = FakeApiService(
          onFetchCascadeMessages: (String cascadeId) async =>
              <Map<String, dynamic>>[
                <String, dynamic>{
                  'role': 'user',
                  'content': 'recovered prompt',
                },
                <String, dynamic>{
                  'role': 'assistant',
                  'content': 'recovered answer',
                  'thoughts': <String>['thinking'],
                  'steps': <Map<String, dynamic>>[
                    <String, dynamic>{
                      'stepIndex': 2,
                      'toolType': 'run_command',
                      'status': 3,
                      'title': 'run_command',
                      'content': 'done',
                    },
                  ],
                },
              ],
        );

        final chatState = ChatState(
          storage: storage,
          api: api,
          enableIdlePolling: false,
        );

        await waitUntil(
          () =>
              chatState.currentChat != null &&
              chatState.currentChat!.messages.length == 2 &&
              chatState.currentChat!.messages.last.content ==
                  'recovered answer',
        );

        final assistant = chatState.currentChat!.messages.last;
        expect(chatState.currentChatId, 'chat-init');
        expect(assistant.thoughts, <String>['thinking']);
        expect(
          (assistant.steps.single as Map<String, dynamic>)['toolType'],
          'run_command',
        );
        expect(
          storage.lastSavedChats.single.messages.last.content,
          'recovered answer',
        );
      },
    );

    test(
      'switchToChat hydrates richer recovered messages for cascaded chat',
      () async {
        final chatA = ChatSession(
          id: 'chat-a',
          title: 'First',
          messages: <ChatMessageModel>[
            ChatMessageModel(role: 'user', content: 'hello'),
          ],
          createdAt: 1,
          updatedAt: 1,
        );
        final chatB = ChatSession(
          id: 'chat-b',
          title: 'Recovered second',
          messages: <ChatMessageModel>[
            ChatMessageModel(role: 'user', content: 'stale second'),
          ],
          cascadeId: 'cid-b',
          createdAt: 2,
          updatedAt: 2,
        );
        final storage = FakeChatStorage(
          initialChats: <ChatSession>[chatA, chatB],
        );
        final fetchedCascadeIds = <String>[];
        final api = FakeApiService(
          onFetchCascadeMessages: (String cascadeId) async {
            fetchedCascadeIds.add(cascadeId);
            if (cascadeId != 'cid-b') {
              return <Map<String, dynamic>>[];
            }
            return <Map<String, dynamic>>[
              <String, dynamic>{'role': 'user', 'content': 'fresh second'},
              <String, dynamic>{
                'role': 'assistant',
                'content': 'second answer',
                'pendingQuestion': '继续吗？',
                'pendingOptions': <String>['1', '2'],
              },
            ];
          },
        );

        final chatState = ChatState(
          storage: storage,
          api: api,
          enableIdlePolling: false,
        );

        await waitUntil(() => chatState.currentChatId == 'chat-a');
        await chatState.switchToChat('chat-b');

        await waitUntil(
          () =>
              chatState.currentChatId == 'chat-b' &&
              chatState.currentChat != null &&
              chatState.currentChat!.messages.length == 2 &&
              chatState.currentChat!.messages.last.content == 'second answer',
        );

        expect(fetchedCascadeIds, contains('cid-b'));
        expect(chatState.currentChat!.messages.first.content, 'fresh second');
        expect(chatState.currentChat!.messages.last.pendingQuestion, '继续吗？');
        expect(chatState.currentChat!.messages.last.pendingOptions, <String>[
          '1',
          '2',
        ]);
      },
    );

    test('pending queue is scoped to the active chat', () async {
      final controllers = <StreamController<String>>[
        StreamController<String>(),
        StreamController<String>(),
      ];
      var sendCallCount = 0;

      final api = FakeApiService(
        onSendChatStream:
            ({
              required List<Map<String, dynamic>> messages,
              required String model,
              String? cascadeId,
              String? agentId,
              List<String>? allowedTools,
              String? systemPromptAppend,
              String? mode,
              String? workdir,
              bool? artifactsMode,
            }) async {
              final controller = controllers[sendCallCount++];
              return (controller.stream, http.Client());
            },
      );

      final chatState = ChatState(
        storage: FakeChatStorage(),
        api: api,
        autoInit: false,
        enableIdlePolling: false,
      );
      chatState.selectedModel = 'test-model';

      await chatState.createNewChat();
      final chatA = chatState.currentChatId!;
      await chatState.createNewChat();
      final chatB = chatState.currentChatId!;

      await chatState.switchToChat(chatA);
      final firstSend = chatState.sendMessage('first');
      await Future<void>.delayed(const Duration(milliseconds: 10));
      await chatState.sendMessage('queued in A');

      expect(chatState.pendingMessageCount, 1);
      expect(chatState.pendingMessages.single['text'], 'queued in A');

      await chatState.switchToChat(chatB);
      expect(chatState.pendingMessageCount, 0);
      expect(chatState.pendingMessages, isEmpty);

      await chatState.switchToChat(chatA);
      expect(chatState.pendingMessageCount, 1);
      expect(chatState.pendingMessages.single['text'], 'queued in A');

      await controllers[0].close();
      await firstSend;
      await waitUntil(() => sendCallCount == 2);
      await controllers[1].close();
      await Future<void>.delayed(const Duration(milliseconds: 10));
    });

    test(
      'queued messages keep their original chat after switching away',
      () async {
        final controllers = <StreamController<String>>[
          StreamController<String>(),
          StreamController<String>(),
        ];
        final capturedPayloads = <List<Map<String, dynamic>>>[];
        var sendCallCount = 0;

        final api = FakeApiService(
          onSendChatStream:
              ({
                required List<Map<String, dynamic>> messages,
                required String model,
                String? cascadeId,
                String? agentId,
                List<String>? allowedTools,
                String? systemPromptAppend,
                String? mode,
                String? workdir,
                bool? artifactsMode,
              }) async {
                capturedPayloads.add(
                  messages
                      .map((message) => Map<String, dynamic>.from(message))
                      .toList(),
                );
                final controller = controllers[sendCallCount++];
                return (controller.stream, http.Client());
              },
        );

        final chatState = ChatState(
          storage: FakeChatStorage(),
          api: api,
          autoInit: false,
          enableIdlePolling: false,
        );
        chatState.selectedModel = 'test-model';

        await chatState.createNewChat();
        final chatA = chatState.currentChatId!;
        await chatState.createNewChat();
        final chatB = chatState.currentChatId!;

        await chatState.switchToChat(chatA);
        final firstSend = chatState.sendMessage('first');
        await Future<void>.delayed(const Duration(milliseconds: 10));
        await chatState.sendMessage('second in A');
        await chatState.switchToChat(chatB);

        await controllers[0].close();
        await firstSend;
        await waitUntil(() => sendCallCount == 2);

        expect(chatState.currentChatId, chatB);
        expect(capturedPayloads[1].last['content'], 'second in A');

        final chatAState = chatState.chatHistory.firstWhere(
          (chat) => chat.id == chatA,
        );
        expect(
          chatAState.messages
              .where((message) => message.role == 'user')
              .map((message) => message.content),
          contains('second in A'),
        );

        await controllers[1].close();
        await Future<void>.delayed(const Duration(milliseconds: 10));
      },
    );

    test(
      'another chat can send immediately while the first chat is still streaming',
      () async {
        final capturedPayloads = <List<Map<String, dynamic>>>[];
        final controllerA = StreamController<String>();
        final controllerB = StreamController<String>();
        controllerA.onListen = () {
          controllerA.add(
            'data: {"cascade_id":"cid-a","choices":[{"delta":{}}]}',
          );
        };
        controllerB.onListen = () {
          controllerB.add(
            'data: {"cascade_id":"cid-b","choices":[{"delta":{}}]}',
          );
        };

        final controllers = <StreamController<String>>[
          controllerA,
          controllerB,
        ];
        var sendCallCount = 0;

        final api = FakeApiService(
          onSendChatStream:
              ({
                required List<Map<String, dynamic>> messages,
                required String model,
                String? cascadeId,
                String? agentId,
                List<String>? allowedTools,
                String? systemPromptAppend,
                String? mode,
                String? workdir,
                bool? artifactsMode,
              }) async {
                capturedPayloads.add(
                  messages
                      .map((message) => Map<String, dynamic>.from(message))
                      .toList(),
                );
                final controller = controllers[sendCallCount++];
                return (controller.stream, http.Client());
              },
        );

        final chatState = ChatState(
          storage: FakeChatStorage(),
          api: api,
          autoInit: false,
          enableIdlePolling: false,
        );
        chatState.selectedModel = 'test-model';

        await chatState.createNewChat();
        final chatA = chatState.currentChatId!;
        await chatState.createNewChat();
        final chatB = chatState.currentChatId!;

        await chatState.switchToChat(chatA);
        final firstSend = chatState.sendMessage('first');
        await Future<void>.delayed(const Duration(milliseconds: 10));

        await chatState.switchToChat(chatB);
        final secondSend = chatState.sendMessage('sent immediately in B');
        await waitUntil(() => sendCallCount == 2);

        expect(chatState.pendingMessages, isEmpty);
        expect(chatState.isCurrentChatStreaming, isTrue);
        expect(chatState.hasActiveStreaming, isTrue);
        expect(chatState.isOtherChatStreaming, isTrue);
        expect(capturedPayloads[1].last['content'], 'sent immediately in B');

        await chatState.switchToChat(chatA);
        expect(chatState.isCurrentChatStreaming, isTrue);
        expect(chatState.pendingMessages, isEmpty);

        await controllerA.close();
        await controllerB.close();
        await Future.wait<void>(<Future<void>>[firstSend, secondSend]);
      },
    );

    test(
      'cancelStream targets the active streaming chat even when another chat is open',
      () async {
        final streamController = StreamController<String>();
        streamController.onListen = () {
          streamController.add(
            'data: {"cascade_id":"cid-active","choices":[{"delta":{}}]}',
          );
        };

        String? cancelledCascadeId;
        final api = FakeApiService();
        api.onSendChatStream =
            ({
              required List<Map<String, dynamic>> messages,
              required String model,
              String? cascadeId,
              String? agentId,
              List<String>? allowedTools,
              String? systemPromptAppend,
              String? mode,
              String? workdir,
              bool? artifactsMode,
            }) async {
              return (streamController.stream, http.Client());
            };
        api.onCancelCascade = (String cascadeId) async {
          cancelledCascadeId = cascadeId;
          streamController.addError(
            Exception('Connection closed while receiving data'),
          );
          await streamController.close();
          return true;
        };

        final chatState = ChatState(
          storage: FakeChatStorage(),
          api: api,
          autoInit: false,
          enableIdlePolling: false,
        );
        chatState.selectedModel = 'test-model';

        await chatState.createNewChat();
        final chatA = chatState.currentChatId!;
        await chatState.createNewChat();
        final chatB = chatState.currentChatId!;

        await chatState.switchToChat(chatA);
        final sendFuture = chatState.sendMessage('hello');
        await Future<void>.delayed(const Duration(milliseconds: 10));

        await chatState.switchToChat(chatB);
        await chatState.cancelStream();
        await sendFuture;

        expect(cancelledCascadeId, 'cid-active');
        expect(chatState.currentChatId, chatB);
        expect(chatState.streamingChatId, isNull);
      },
    );

    test(
      'deleteChat cancels the active streaming chat before removing it',
      () async {
        final streamController = StreamController<String>();
        streamController.onListen = () {
          streamController.add(
            'data: {"cascade_id":"cid-delete","choices":[{"delta":{}}]}',
          );
        };

        String? cancelledCascadeId;
        final api = FakeApiService();
        api.onSendChatStream =
            ({
              required List<Map<String, dynamic>> messages,
              required String model,
              String? cascadeId,
              String? agentId,
              List<String>? allowedTools,
              String? systemPromptAppend,
              String? mode,
              String? workdir,
              bool? artifactsMode,
            }) async {
              return (streamController.stream, http.Client());
            };
        api.onCancelCascade = (String cascadeId) async {
          cancelledCascadeId = cascadeId;
          streamController.addError(
            Exception('Connection closed while receiving data'),
          );
          await streamController.close();
          return true;
        };

        final chatState = ChatState(
          storage: FakeChatStorage(),
          api: api,
          autoInit: false,
          enableIdlePolling: false,
        );
        chatState.selectedModel = 'test-model';

        await chatState.createNewChat();
        final chatA = chatState.currentChatId!;
        await chatState.createNewChat();
        final chatB = chatState.currentChatId!;

        await chatState.switchToChat(chatA);
        final sendFuture = chatState.sendMessage('hello');
        await Future<void>.delayed(const Duration(milliseconds: 10));

        await chatState.switchToChat(chatB);
        await chatState.deleteChat(chatA);
        await sendFuture;

        expect(cancelledCascadeId, 'cid-delete');
        expect(chatState.chatHistory.any((chat) => chat.id == chatA), isFalse);
        expect(chatState.currentChatId, chatB);
        expect(chatState.streamingChatId, isNull);
        expect(chatState.isStreaming, isFalse);
      },
    );

    test(
      'cancelStream marks the turn as cancelled instead of connection interrupted',
      () async {
        final streamController = StreamController<String>();
        streamController.onListen = () {
          streamController.add(
            'data: {"cascade_id":"cid-cancel","choices":[{"delta":{}}]}',
          );
        };

        final api = FakeApiService();
        api.onSendChatStream =
            ({
              required List<Map<String, dynamic>> messages,
              required String model,
              String? cascadeId,
              String? agentId,
              List<String>? allowedTools,
              String? systemPromptAppend,
              String? mode,
              String? workdir,
              bool? artifactsMode,
            }) async {
              return (streamController.stream, http.Client());
            };
        api.onCancelCascade = (String cascadeId) async {
          streamController.addError(
            Exception('Connection closed while receiving data'),
          );
          await streamController.close();
          return true;
        };

        final chatState = ChatState(
          storage: FakeChatStorage(),
          api: api,
          autoInit: false,
          enableIdlePolling: false,
        );
        chatState.selectedModel = 'test-model';

        await chatState.createNewChat();
        final sendFuture = chatState.sendMessage('hello');
        await Future<void>.delayed(const Duration(milliseconds: 10));

        expect(chatState.currentChat?.cascadeId, 'cid-cancel');
        await chatState.cancelStream();
        await sendFuture;

        final assistant = chatState.currentChat!.messages.last;
        expect(assistant.role, 'assistant');
        expect(assistant.content, '⏹ 已取消');
        expect(assistant.content.contains('连接中断'), isFalse);
        expect(chatState.isStreaming, isFalse);
      },
    );

    test(
      'attachToBackgroundStream restores assistant snapshot on transient resume error',
      () async {
        final api = FakeApiService(
          onResumeCascadeStream: (String cascadeId) async {
            return (
              Stream<String>.error(
                Exception('Connection closed while receiving data'),
              ),
              http.Client(),
            );
          },
        );
        final storage = FakeChatStorage();
        final assistant = ChatMessageModel(
          role: 'assistant',
          content: 'partial answer',
          thoughts: <String>['thinking'],
          steps: <dynamic>[
            <String, dynamic>{'title': 'run', 'status': 1},
          ],
        );
        final chat = ChatSession(
          id: 'chat-1',
          title: 'Test',
          messages: <ChatMessageModel>[
            ChatMessageModel(role: 'user', content: 'hi'),
            assistant,
          ],
          cascadeId: 'cid-attach',
          createdAt: 1,
          updatedAt: 1,
        );

        final chatState = ChatState(
          storage: storage,
          api: api,
          autoInit: false,
          enableIdlePolling: false,
        );
        chatState.chatHistory = <ChatSession>[chat];
        chatState.currentChatId = chat.id;

        await chatState.attachToBackgroundStreamForTesting(chat);

        expect(chat.messages.length, 2);
        expect(assistant.content, 'partial answer');
        expect(assistant.thoughts, <String>['thinking']);
        expect((assistant.steps.single as Map<String, dynamic>)['status'], 1);
        expect(chatState.isStreaming, isFalse);
        expect(
          storage.lastSavedChats.single.messages.last.content,
          'partial answer',
        );
      },
    );

    test(
      'attachToBackgroundStream restores step-only snapshot without finalizing it',
      () async {
        final api = FakeApiService(
          onResumeCascadeStream: (String cascadeId) async {
            return (
              Stream<String>.error(
                Exception('SocketException: connection reset by peer'),
              ),
              http.Client(),
            );
          },
        );
        final assistant = ChatMessageModel(
          role: 'assistant',
          content: '',
          thoughts: <String>['still thinking'],
          steps: <dynamic>[
            <String, dynamic>{'title': 'step-only', 'status': 1},
          ],
        );
        final chat = ChatSession(
          id: 'chat-2',
          title: 'Test 2',
          messages: <ChatMessageModel>[
            ChatMessageModel(role: 'user', content: 'go'),
            assistant,
          ],
          cascadeId: 'cid-steps',
          createdAt: 2,
          updatedAt: 2,
        );

        final chatState = ChatState(
          storage: FakeChatStorage(),
          api: api,
          autoInit: false,
          enableIdlePolling: false,
        );
        chatState.chatHistory = <ChatSession>[chat];
        chatState.currentChatId = chat.id;

        await chatState.attachToBackgroundStreamForTesting(chat);

        expect(chat.messages.length, 2);
        expect(assistant.content, isEmpty);
        expect(assistant.thoughts, <String>['still thinking']);
        expect((assistant.steps.single as Map<String, dynamic>)['status'], 1);
        expect(chatState.isStreaming, isFalse);
      },
    );

    test(
      'idle-poll attach stays false for running sessions already fully rendered',
      () {
        final chatState = ChatState(
          storage: FakeChatStorage(),
          api: FakeApiService(),
          autoInit: false,
          enableIdlePolling: false,
        );

        final shouldAttach = chatState.shouldAttachDuringIdlePollForTesting(
          status: 'running',
          turnCount: 3,
          chunkCount: 12,
          renderedTurnCount: 3,
        );

        expect(shouldAttach, isFalse);
      },
    );

    test(
      'idle-poll attach stays true for running sessions that have unrendered progress',
      () {
        final chatState = ChatState(
          storage: FakeChatStorage(),
          api: FakeApiService(),
          autoInit: false,
          enableIdlePolling: false,
        );

        expect(
          chatState.shouldAttachDuringIdlePollForTesting(
            status: 'running',
            turnCount: 4,
            chunkCount: 12,
            renderedTurnCount: 3,
          ),
          isTrue,
        );

        expect(
          chatState.shouldAttachDuringIdlePollForTesting(
            status: 'running',
            turnCount: 0,
            chunkCount: 5,
            renderedTurnCount: 0,
          ),
          isTrue,
        );
      },
    );

    test(
      'idle-poll attach remains true for completed sessions with newer turns',
      () {
        final chatState = ChatState(
          storage: FakeChatStorage(),
          api: FakeApiService(),
          autoInit: false,
          enableIdlePolling: false,
        );

        final shouldAttach = chatState.shouldAttachDuringIdlePollForTesting(
          status: 'completed',
          turnCount: 2,
          chunkCount: 3,
          renderedTurnCount: 1,
        );

        expect(shouldAttach, isTrue);
      },
    );
  });
}
