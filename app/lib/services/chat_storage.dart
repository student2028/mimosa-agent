import 'dart:convert';
import 'package:shared_preferences/shared_preferences.dart';
import '../models/chat_model.dart';

class ChatStorage {
  static const String _key = 'mimosa:chat-history';

  Future<void> saveChats(List<ChatSession> chats) async {
    final prefs = await SharedPreferences.getInstance();
    final String data = jsonEncode(chats.map((c) => c.toJson()).toList());
    await prefs.setString(_key, data);
  }

  Future<List<ChatSession>> loadChats() async {
    final prefs = await SharedPreferences.getInstance();
    final String? data = prefs.getString(_key);
    if (data == null) {
      return [];
    }
    try {
      final List<dynamic> jsonList = jsonDecode(data);
      return jsonList.map((j) => ChatSession.fromJson(j)).toList();
    } catch (e) {
      return [];
    }
  }
}
