import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mimosa_app/services/api_service.dart';

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({
      'mimosa:backend-url': 'http://127.0.0.1:8000',
    });
  });

  test('ApiService can connect to backend and fetch models', () async {
    final api = ApiService();
    final models = await api.fetchModels();

    // We expect the local backend to return models.
    expect(models, isA<List>());
    if (models.isNotEmpty) {
      expect(models.first, isA<Map>());
    }
  });
}
