import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../theme.dart';

class MarkdownText extends StatelessWidget {
  final String text;
  final bool streaming;
  final double fontSize;

  const MarkdownText(
    this.text, {
    super.key,
    this.streaming = false,
    this.fontSize = 14.5,
  });

  @override
  Widget build(BuildContext context) {
    final rendered = streaming ? '$text▍' : text;
    final blocks = _parseBlocks(rendered);
    final children = <Widget>[];
    for (final b in blocks) {
      if (children.isNotEmpty) children.add(const SizedBox(height: 8));
      children.add(_buildBlock(b));
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: children,
    );
  }

  Widget _buildBlock(_Block b) {
    final base = TextStyle(
      color: AppColors.text,
      fontSize: fontSize,
      height: 1.5,
      fontWeight: FontWeight.w400,
    );
    switch (b.type) {
      case _BlockType.code:
        return _CodeBlock(language: b.language, code: b.text);
      case _BlockType.heading1:
        return SelectableText.rich(
          TextSpan(
            children: _inlineSpans(b.text, base.copyWith(
              fontSize: fontSize + 5,
              fontWeight: FontWeight.w700,
              height: 1.3,
            )),
          ),
        );
      case _BlockType.heading2:
        return SelectableText.rich(
          TextSpan(
            children: _inlineSpans(b.text, base.copyWith(
              fontSize: fontSize + 2.5,
              fontWeight: FontWeight.w700,
              height: 1.35,
            )),
          ),
        );
      case _BlockType.heading3:
        return SelectableText.rich(
          TextSpan(
            children: _inlineSpans(b.text, base.copyWith(
              fontSize: fontSize + 0.5,
              fontWeight: FontWeight.w700,
            )),
          ),
        );
      case _BlockType.bullet:
        return Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.only(top: 8, right: 9),
              child: Container(
                width: 4,
                height: 4,
                decoration: const BoxDecoration(
                  color: AppColors.textDim,
                  shape: BoxShape.circle,
                ),
              ),
            ),
            Expanded(
              child: SelectableText.rich(
                TextSpan(children: _inlineSpans(b.text, base)),
              ),
            ),
          ],
        );
      case _BlockType.number:
        return Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SizedBox(
              width: 26,
              child: Padding(
                padding: const EdgeInsets.only(top: 1),
                child: Text(
                  '${b.index ?? 0}.',
                  style: base.copyWith(color: AppColors.textDim, fontWeight: FontWeight.w600),
                ),
              ),
            ),
            Expanded(
              child: SelectableText.rich(
                TextSpan(children: _inlineSpans(b.text, base)),
              ),
            ),
          ],
        );
      case _BlockType.quote:
        return Container(
          padding: const EdgeInsets.only(left: 12, top: 2, bottom: 2),
          decoration: const BoxDecoration(
            border: Border(left: BorderSide(color: AppColors.borderStrong, width: 2)),
          ),
          child: SelectableText.rich(
            TextSpan(
              children: _inlineSpans(
                b.text,
                base.copyWith(color: AppColors.textSoft, fontStyle: FontStyle.italic),
              ),
            ),
          ),
        );
      case _BlockType.hr:
        return const Padding(
          padding: EdgeInsets.symmetric(vertical: 4),
          child: Divider(color: AppColors.border, height: 1),
        );
      case _BlockType.paragraph:
        return SelectableText.rich(
          TextSpan(children: _inlineSpans(b.text, base)),
        );
    }
  }
}

enum _BlockType { paragraph, heading1, heading2, heading3, bullet, number, quote, code, hr }

class _Block {
  final _BlockType type;
  final String text;
  final String language;
  final int? index;

  const _Block(this.type, this.text, {this.language = '', this.index});
}

final _reFence = RegExp(r'^\s*```(.*)$');
final _reH1 = RegExp(r'^#\s+(.*)$');
final _reH2 = RegExp(r'^##\s+(.*)$');
final _reH3 = RegExp(r'^###+\s+(.*)$');
final _reBullet = RegExp(r'^\s*[-*•]\s+(.*)$');
final _reNumber = RegExp(r'^\s*(\d+)[.)]\s+(.*)$');
final _reQuote = RegExp(r'^\s*>\s?(.*)$');
final _reHr = RegExp(r'^\s*([-*_])\s*(\1\s*){2,}$');

List<_Block> _parseBlocks(String text) {
  final lines = text.replaceAll('\r\n', '\n').split('\n');
  final blocks = <_Block>[];
  final para = <String>[];
  var inCode = false;
  var codeLang = '';
  final code = <String>[];

  void flushPara() {
    if (para.isEmpty) return;
    final joined = para.join('\n').trim();
    if (joined.isNotEmpty) {
      blocks.add(_Block(_BlockType.paragraph, joined));
    }
    para.clear();
  }

  for (final line in lines) {
    if (inCode) {
      if (_reFence.hasMatch(line)) {
        blocks.add(_Block(_BlockType.code, code.join('\n'), language: codeLang));
        code.clear();
        codeLang = '';
        inCode = false;
      } else {
        code.add(line);
      }
      continue;
    }
    final fence = _reFence.firstMatch(line);
    if (fence != null) {
      flushPara();
      inCode = true;
      codeLang = (fence.group(1) ?? '').trim();
      continue;
    }
    if (line.trim().isEmpty) {
      flushPara();
      continue;
    }
    final h1 = _reH1.firstMatch(line);
    if (h1 != null) {
      flushPara();
      blocks.add(_Block(_BlockType.heading1, h1.group(1) ?? ''));
      continue;
    }
    final h2 = _reH2.firstMatch(line);
    if (h2 != null) {
      flushPara();
      blocks.add(_Block(_BlockType.heading2, h2.group(1) ?? ''));
      continue;
    }
    final h3 = _reH3.firstMatch(line);
    if (h3 != null) {
      flushPara();
      blocks.add(_Block(_BlockType.heading3, h3.group(1) ?? ''));
      continue;
    }
    if (_reHr.hasMatch(line)) {
      flushPara();
      blocks.add(const _Block(_BlockType.hr, ''));
      continue;
    }
    final quote = _reQuote.firstMatch(line);
    if (quote != null) {
      flushPara();
      blocks.add(_Block(_BlockType.quote, quote.group(1) ?? ''));
      continue;
    }
    final bullet = _reBullet.firstMatch(line);
    if (bullet != null) {
      flushPara();
      blocks.add(_Block(_BlockType.bullet, bullet.group(1) ?? ''));
      continue;
    }
    final num = _reNumber.firstMatch(line);
    if (num != null) {
      flushPara();
      blocks.add(_Block(
        _BlockType.number,
        num.group(2) ?? '',
        index: int.tryParse(num.group(1) ?? ''),
      ));
      continue;
    }
    para.add(line);
  }
  if (inCode) {
    blocks.add(_Block(_BlockType.code, code.join('\n'), language: codeLang));
  }
  flushPara();
  return blocks;
}

final _reInline = RegExp(
  r'(\*\*[^*\n]+\*\*|__[^_\n]+__|\*[^*\n]+\*|`[^`\n]+`)',
);

List<InlineSpan> _inlineSpans(String text, TextStyle base) {
  final spans = <InlineSpan>[];
  var pos = 0;
  for (final m in _reInline.allMatches(text)) {
    if (m.start > pos) {
      spans.add(TextSpan(text: text.substring(pos, m.start), style: base));
    }
    final tok = m.group(0)!;
    if (tok.startsWith('**') || tok.startsWith('__')) {
      spans.add(TextSpan(
        text: tok.substring(2, tok.length - 2),
        style: base.copyWith(fontWeight: FontWeight.w700),
      ));
    } else if (tok.startsWith('`')) {
      spans.add(TextSpan(
        text: tok.substring(1, tok.length - 1),
        style: base.copyWith(
          fontFamily: kMonoFont,
          fontSize: (base.fontSize ?? 14) - 1.5,
          color: AppColors.textSoft,
          backgroundColor: AppColors.codeBg,
        ),
      ));
    } else if (tok.startsWith('*') && tok.length > 2) {
      spans.add(TextSpan(
        text: tok.substring(1, tok.length - 1),
        style: base.copyWith(fontStyle: FontStyle.italic),
      ));
    } else {
      spans.add(TextSpan(text: tok, style: base));
    }
    pos = m.end;
  }
  if (pos < text.length) {
    spans.add(TextSpan(text: text.substring(pos), style: base));
  }
  return spans;
}

class _CodeBlock extends StatefulWidget {
  final String language;
  final String code;

  const _CodeBlock({required this.language, required this.code});

  @override
  State<_CodeBlock> createState() => _CodeBlockState();
}

class _CodeBlockState extends State<_CodeBlock> {
  bool _copied = false;

  Future<void> _copy() async {
    await Clipboard.setData(ClipboardData(text: widget.code));
    if (!mounted) return;
    setState(() => _copied = true);
    Future<void>.delayed(const Duration(milliseconds: 1400), () {
      if (mounted) setState(() => _copied = false);
    });
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      decoration: BoxDecoration(
        color: AppColors.codeBg,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: AppColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Container(
            padding: const EdgeInsets.only(left: 12, right: 6, top: 4, bottom: 4),
            decoration: const BoxDecoration(
              border: Border(bottom: BorderSide(color: AppColors.border, width: 1)),
            ),
            child: Row(
              children: [
                Text(
                  widget.language.isEmpty ? 'код' : widget.language,
                  style: const TextStyle(
                    color: AppColors.textFaint,
                    fontSize: 11,
                    fontFamily: kMonoFont,
                  ),
                ),
                const Spacer(),
                TextButton(
                  onPressed: _copy,
                  style: TextButton.styleFrom(
                    foregroundColor: AppColors.textDim,
                    minimumSize: const Size(0, 26),
                    padding: const EdgeInsets.symmetric(horizontal: 8),
                    tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  ),
                  child: Text(
                    _copied ? 'скопировано' : 'копировать',
                    style: const TextStyle(fontSize: 11),
                  ),
                ),
              ],
            ),
          ),
          SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            padding: const EdgeInsets.all(12),
            child: SelectableText(
              widget.code,
              style: const TextStyle(
                fontFamily: kMonoFont,
                fontSize: 12.5,
                height: 1.5,
                color: AppColors.textSoft,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

