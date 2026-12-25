import 'package:flutter/material.dart';

import '../models.dart';
import '../store/assistant_store.dart';
import '../theme.dart';
import 'markdown_text.dart';

class ChatFeed extends StatefulWidget {
  final AssistantStore store;

  const ChatFeed({super.key, required this.store});

  @override
  State<ChatFeed> createState() => _ChatFeedState();
}

class _ChatFeedState extends State<ChatFeed> {
  final ScrollController _scroll = ScrollController();
  bool _autoScroll = true;
  bool _programmatic = false;
  int _lastTick = -1;
  String _lastChatId = '';
  int _lastCount = -1;

  @override
  void initState() {
    super.initState();
    _scroll.addListener(_onScroll);
  }

  @override
  void dispose() {
    _scroll.removeListener(_onScroll);
    _scroll.dispose();
    super.dispose();
  }

  void _onScroll() {
    if (_programmatic || !_scroll.hasClients) return;
    final pos = _scroll.position;
    _autoScroll = pos.pixels >= pos.maxScrollExtent - 90;
  }

  void _scheduleScroll({bool force = false}) {
    if (!force && !_autoScroll) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || !_scroll.hasClients) return;
      final target = _scroll.position.maxScrollExtent;
      if ((_scroll.position.pixels - target).abs() < 2) return;
      _programmatic = true;
      _scroll
          .animateTo(
            target,
            duration: const Duration(milliseconds: 170),
            curve: Curves.easeOutCubic,
          )
          .whenComplete(() {
        Future<void>.delayed(const Duration(milliseconds: 60), () {
          _programmatic = false;
        });
      });
    });
  }

  @override
  Widget build(BuildContext context) {
    final store = widget.store;
    final showStreaming = store.streamingAnswer.isNotEmpty ||
        store.mode == 'thinking' ||
        store.mode == 'searching' ||
        (store.mode == 'answering' && store.isStreaming);
    final empty = store.messages.isEmpty && !showStreaming;

    if (store.scrollTick != _lastTick) {
      _lastTick = store.scrollTick;
      _autoScroll = true;
      _scheduleScroll(force: true);
    }
    if (store.activeChatId != _lastChatId) {
      _lastChatId = store.activeChatId;
      _autoScroll = true;
      _scheduleScroll(force: true);
    }
    if (store.messages.length != _lastCount) {
      final grew = store.messages.length > _lastCount;
      _lastCount = store.messages.length;
      if (grew) {
        _scheduleScroll();
      }
    }

    if (empty) {
      return Expanded(
        child: _EmptyState(onPrompt: store.sendText),
      );
    }

    final total = store.messages.length + (showStreaming ? 1 : 0);
    return Expanded(
      child: Scrollbar(
        controller: _scroll,
        child: ListView.builder(
          controller: _scroll,
          padding: const EdgeInsets.fromLTRB(26, 14, 26, 16),
          itemCount: total,
          itemBuilder: (context, index) {
            if (index < store.messages.length) {
              return Padding(
                padding: const EdgeInsets.only(bottom: 18),
                child: _MessageBubble(message: store.messages[index]),
              );
            }
            return _StreamingBubble(store: store);
          },
        ),
      ),
    );
  }
}

class _EmptyState extends StatelessWidget {
  final ValueChanged<String> onPrompt;

  const _EmptyState({required this.onPrompt});

  @override
  Widget build(BuildContext context) {
    const examples = [
      'Который сейчас час?',
      'Сколько будет 17 × 23?',
      'Перечисли файлы в рабочей папке',
    ];
    return LayoutBuilder(
        builder: (context, constraints) {
          return SingleChildScrollView(
            padding: const EdgeInsets.symmetric(horizontal: 32, vertical: 28),
            child: ConstrainedBox(
              constraints: BoxConstraints(minHeight: constraints.maxHeight - 56),
              child: Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Container(
                      width: 86,
                      height: 86,
                      decoration: BoxDecoration(
                        shape: BoxShape.circle,
                        color: AppColors.surface,
                        border: Border.all(color: AppColors.border),
                      ),
                      child: const Center(
                        child: SizedBox(
                          width: 38,
                          height: 30,
                          child: CustomPaint(painter: _HeroWavePainter()),
                        ),
                      ),
                    ),
                    const SizedBox(height: 24),
                    const Text(
                      'Спросите что угодно',
                      style: TextStyle(
                        color: AppColors.text,
                        fontSize: 22,
                        fontWeight: FontWeight.w600,
                        letterSpacing: -0.2,
                      ),
                    ),
                    const SizedBox(height: 9),
                    const SizedBox(
                      width: 420,
                      child: Text(
                        'Нажмите круг или правый Ctrl, чтобы начать запись. '
                        'Для голосовой активации скажите «Орнит».',
                        textAlign: TextAlign.center,
                        style: TextStyle(
                          color: AppColors.textDim,
                          fontSize: 13,
                          height: 1.55,
                        ),
                      ),
                    ),
                    const SizedBox(height: 28),
                    Wrap(
                      spacing: 8,
                      runSpacing: 8,
                      alignment: WrapAlignment.center,
                      children: [
                        for (final e in examples)
                          _ExampleChip(
                            label: e,
                            onTap: () => onPrompt(e),
                          ),
                      ],
                    ),
                  ],
                ),
              ),
            ),
          );
        },
      );
  }
}

class _ExampleChip extends StatefulWidget {
  final String label;
  final VoidCallback onTap;

  const _ExampleChip({required this.label, required this.onTap});

  @override
  State<_ExampleChip> createState() => _ExampleChipState();
}

class _ExampleChipState extends State<_ExampleChip> {
  bool _hover = false;

  @override
  Widget build(BuildContext context) {
    return MouseRegion(
      cursor: SystemMouseCursors.click,
      onEnter: (_) => setState(() => _hover = true),
      onExit: (_) => setState(() => _hover = false),
      child: GestureDetector(
        onTap: widget.onTap,
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 130),
          padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 8),
          decoration: BoxDecoration(
            color: _hover ? AppColors.hover : AppColors.surface,
            borderRadius: BorderRadius.circular(9),
            border: Border.all(
              color: _hover ? AppColors.borderStrong : AppColors.border,
            ),
          ),
          child: Text(
            widget.label,
            style: TextStyle(
              color: _hover ? AppColors.textSoft : AppColors.textDim,
              fontSize: 12,
            ),
          ),
        ),
      ),
    );
  }
}

class _HeroWavePainter extends CustomPainter {
  const _HeroWavePainter();

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = AppColors.textDim
      ..strokeWidth = 2.2
      ..strokeCap = StrokeCap.round;
    final heights = [10.0, 20.0, 30.0, 17.0, 25.0, 13.0, 9.0];
    final gap = size.width / heights.length;
    for (var i = 0; i < heights.length; i++) {
      final x = gap * i + gap / 2;
      final h = heights[i] * (size.height / 30.0);
      canvas.drawLine(
        Offset(x, size.height / 2 - h / 2),
        Offset(x, size.height / 2 + h / 2),
        paint,
      );
    }
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}

class _MessageBubble extends StatelessWidget {
  final ChatMessage message;

  const _MessageBubble({required this.message});

  @override
  Widget build(BuildContext context) {
    if (message.isUser) {
      return Align(
        alignment: Alignment.centerRight,
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 620),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: [
              const Padding(
                padding: EdgeInsets.only(right: 4, bottom: 5),
                child: Text(
                  'ВЫ',
                  style: TextStyle(
                    color: AppColors.textGhost,
                    fontSize: 9.5,
                    fontWeight: FontWeight.w600,
                    letterSpacing: 1.4,
                  ),
                ),
              ),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 15, vertical: 11),
                decoration: BoxDecoration(
                  color: AppColors.bubble,
                  borderRadius: const BorderRadius.only(
                    topLeft: Radius.circular(15),
                    topRight: Radius.circular(5),
                    bottomLeft: Radius.circular(15),
                    bottomRight: Radius.circular(15),
                  ),
                  border: Border.all(color: AppColors.border),
                ),
                child: SelectableText(
                  message.content,
                  style: const TextStyle(
                    color: AppColors.text,
                    fontSize: 14,
                    height: 1.45,
                  ),
                ),
              ),
            ],
          ),
        ),
      );
    }
    return _AssistantLayout(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          MarkdownText(message.content),
          if (message.stats != null && message.stats!.formatted.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(top: 9),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  const Icon(
                    Icons.speed_rounded,
                    size: 12,
                    color: AppColors.textGhost,
                  ),
                  const SizedBox(width: 5),
                  Text(
                    message.stats!.formatted,
                    style: const TextStyle(
                      color: AppColors.textFaint,
                      fontSize: 10.5,
                      fontFamily: kMonoFont,
                    ),
                  ),
                ],
              ),
            ),
        ],
      ),
    );
  }
}

class _AssistantLayout extends StatelessWidget {
  final Widget child;

  const _AssistantLayout({required this.child});

  @override
  Widget build(BuildContext context) {
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Container(
          width: 28,
          height: 28,
          margin: const EdgeInsets.only(top: 2),
          decoration: BoxDecoration(
            shape: BoxShape.circle,
            color: AppColors.surfaceHigh,
            border: Border.all(color: AppColors.border),
          ),
          child: const Center(
            child: SizedBox(
              width: 14,
              height: 14,
              child: CustomPaint(painter: _MiniWavePainter()),
            ),
          ),
        ),
        const SizedBox(width: 13),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Padding(
                padding: EdgeInsets.only(bottom: 5),
                child: Text(
                  'АССИСТЕНТ',
                  style: TextStyle(
                    color: AppColors.textGhost,
                    fontSize: 9.5,
                    fontWeight: FontWeight.w600,
                    letterSpacing: 1.4,
                  ),
                ),
              ),
              ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 880),
                child: child,
              ),
            ],
          ),
        ),
      ],
    );
  }
}

class _MiniWavePainter extends CustomPainter {
  const _MiniWavePainter();

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = AppColors.textDim
      ..strokeWidth = 1.4
      ..strokeCap = StrokeCap.round;
    final heights = [5.0, 10.0, 14.0, 8.0, 11.0, 6.0];
    final gap = size.width / heights.length;
    for (var i = 0; i < heights.length; i++) {
      final x = gap * i + gap / 2;
      final h = heights[i] * (size.height / 14.0);
      canvas.drawLine(
        Offset(x, size.height / 2 - h / 2),
        Offset(x, size.height / 2 + h / 2),
        paint,
      );
    }
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}

class _StreamingBubble extends StatelessWidget {
  final AssistantStore store;

  const _StreamingBubble({required this.store});

  @override
  Widget build(BuildContext context) {
    final text = store.streamingAnswer;
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: _AssistantLayout(
        child: text.isEmpty
            ? Padding(
                padding: const EdgeInsets.symmetric(vertical: 3),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    const _TypingDots(),
                    const SizedBox(width: 10),
                    Text(
                      store.mode == 'searching'
                          ? 'Ищу в интернете…'
                          : 'Думаю…',
                      style: const TextStyle(
                        color: AppColors.textFaint,
                        fontSize: 12.5,
                        fontStyle: FontStyle.italic,
                      ),
                    ),
                  ],
                ),
              )
            : MarkdownText(text, streaming: true),
      ),
    );
  }
}

class _TypingDots extends StatefulWidget {
  const _TypingDots();

  @override
  State<_TypingDots> createState() => _TypingDotsState();
}

class _TypingDotsState extends State<_TypingDots>
    with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(
    vsync: this,
    duration: const Duration(milliseconds: 1100),
  )..repeat();

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return AnimatedBuilder(
      animation: _c,
      builder: (context, _) {
        return Row(
          mainAxisSize: MainAxisSize.min,
          children: List.generate(3, (i) {
            final phase = (_c.value - i * 0.18) % 1.0;
            final a = 0.25 + 0.65 * (phase < 0.5 ? phase * 2 : (1 - phase) * 2);
            return Padding(
              padding: EdgeInsets.only(right: i == 2 ? 0 : 4),
              child: Container(
                width: 5,
                height: 5,
                decoration: BoxDecoration(
                  color: Color.fromRGBO(200, 200, 200, a.clamp(0.0, 1.0)),
                  shape: BoxShape.circle,
                ),
              ),
            );
          }),
        );
      },
    );
  }
}
