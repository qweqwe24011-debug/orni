import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../theme.dart';

class RecordButton extends StatefulWidget {
  final String mode;
  final bool speaking;
  final VoidCallback onTap;
  final double size;

  const RecordButton({
    super.key,
    required this.mode,
    required this.speaking,
    required this.onTap,
    this.size = 56,
  });

  @override
  State<RecordButton> createState() => _RecordButtonState();
}

class _RecordButtonState extends State<RecordButton>
    with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(
    vsync: this,
    duration: const Duration(milliseconds: 1400),
  )..repeat();
  bool _hover = false;

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  bool get _recording => widget.mode == 'recording';
  bool get _waiting => widget.mode == 'waiting';
  bool get _busy =>
      widget.mode == 'thinking' ||
      widget.mode == 'answering' ||
      widget.mode == 'searching' ||
      widget.mode == 'permission';

  String get _tooltip {
    if (_recording) return 'Остановить запись и отправить';
    if (_busy) return 'Остановить генерацию';
    if (_waiting) return 'Идёт распознавание…';
    return 'Начать запись (правый Ctrl)';
  }

  IconData get _icon {
    if (_recording || _busy) return Icons.stop_rounded;
    if (_waiting) return Icons.hourglass_top_rounded;
    return Icons.mic_none_rounded;
  }

  @override
  Widget build(BuildContext context) {
    final active = _recording || _busy || _waiting;
    return Tooltip(
      message: _tooltip,
      child: MouseRegion(
        cursor: SystemMouseCursors.click,
        onEnter: (_) => setState(() => _hover = true),
        onExit: (_) => setState(() => _hover = false),
        child: GestureDetector(
          onTap: widget.onTap,
          behavior: HitTestBehavior.opaque,
          child: SizedBox(
            width: widget.size,
            height: widget.size,
            child: AnimatedBuilder(
              animation: _c,
              builder: (context, _) {
                final t = _c.value;
                final inner = widget.size * 0.71;
                return CustomPaint(
                  painter: _RingPainter(
                    mode: widget.mode,
                    progress: t,
                    active: active,
                  ),
                  child: Center(
                    child: AnimatedScale(
                      scale: _hover ? 1.045 : 1.0,
                      duration: const Duration(milliseconds: 140),
                      curve: Curves.easeOut,
                      child: AnimatedContainer(
                        duration: const Duration(milliseconds: 200),
                        width: inner,
                        height: inner,
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: _recording || _busy
                              ? const Color(0xFF2C2C2C)
                              : (_hover
                                  ? const Color(0xFF292929)
                                  : const Color(0xFF1C1C1C)),
                          border: Border.all(
                            color: _recording || _busy
                                ? AppColors.textSoft
                                : (_hover
                                    ? AppColors.borderStrong
                                    : const Color(0xFF343434)),
                            width: 1.2,
                          ),
                          boxShadow: [
                            BoxShadow(
                              color: Colors.black.withValues(alpha: 0.45),
                              blurRadius: 14,
                              offset: const Offset(0, 4),
                            ),
                          ],
                        ),
                        child: Icon(
                          _icon,
                          size: _waiting
                              ? widget.size * 0.27
                              : widget.size * 0.32,
                          color: _recording || _busy
                              ? AppColors.text
                              : AppColors.textSoft,
                        ),
                      ),
                    ),
                  ),
                );
              },
            ),
          ),
        ),
      ),
    );
  }
}

class _RingPainter extends CustomPainter {
  final String mode;
  final double progress;
  final bool active;

  _RingPainter({required this.mode, required this.progress, required this.active});

  @override
  void paint(Canvas canvas, Size size) {
    final center = Offset(size.width / 2, size.height / 2);
    final radius = size.width / 2 - 2;
    final base = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.2
      ..color = const Color(0xFF242424);
    canvas.drawCircle(center, radius, base);

    if (mode == 'recording') {
      final pulse = (math.sin(progress * math.pi * 2) + 1) / 2;
      final paint = Paint()
        ..style = PaintingStyle.stroke
        ..strokeWidth = 1.6
        ..color = Color.lerp(
          const Color(0xFF585858),
          const Color(0xFFD8D8D8),
          pulse,
        )!;
      canvas.drawCircle(center, radius, paint);
      final outer = Paint()
        ..style = PaintingStyle.stroke
        ..strokeWidth = 1
        ..color = Color.fromRGBO(200, 200, 200, 0.08 + 0.14 * pulse);
      canvas.drawCircle(center, radius + (4 * pulse), outer);
    } else if (mode == 'thinking' ||
        mode == 'searching' ||
        mode == 'answering' ||
        mode == 'waiting') {
      final rect = Rect.fromCircle(center: center, radius: radius);
      final paint = Paint()
        ..style = PaintingStyle.stroke
        ..strokeWidth = 1.8
        ..strokeCap = StrokeCap.round
        ..color = AppColors.textDim;
      canvas.drawArc(
        rect,
        progress * math.pi * 2,
        math.pi * 0.55,
        false,
        paint,
      );
      canvas.drawArc(
        rect,
        progress * math.pi * 2 + math.pi,
        math.pi * 0.28,
        false,
        paint..color = const Color(0xFF5C5C5C),
      );
    }
  }

  @override
  bool shouldRepaint(covariant _RingPainter old) =>
      old.progress != progress || old.mode != mode || old.active != active;
}
