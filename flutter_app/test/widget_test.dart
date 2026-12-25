import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:voice_assistant/models.dart';
import 'package:voice_assistant/widgets/markdown_text.dart';

void main() {
  test('api model parsing', () {
    final m = ModelInfo.fromJson({
      'name': 'api:deepseek-v4-flash-0731:free',
      'provider': 'api',
      'display_name': 'DeepSeek V4 Flash · Free',
      'context_length': 1000000,
    });
    expect(m.isApi, isTrue);
    expect(m.rawId, 'deepseek-v4-flash-0731:free');
    expect(m.label, contains('DeepSeek'));
  });

  testWidgets('markdown renders text and code', (tester) async {
    await tester.pumpWidget(const MaterialApp(
      home: Scaffold(
        body: MarkdownText('# Заголовок\n\nПривет **мир**\n\n```python\nprint(1)\n```'),
      ),
    ));
    expect(find.textContaining('Заголовок'), findsOneWidget);
    expect(find.textContaining('print(1)'), findsOneWidget);
  });
}
