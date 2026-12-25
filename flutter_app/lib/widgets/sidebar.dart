import 'dart:io';

import 'package:flutter/material.dart';

import '../models.dart';
import '../store/assistant_store.dart';
import '../theme.dart';

class Sidebar extends StatelessWidget {
  final AssistantStore store;
  final VoidCallback onOpenSettings;

  const Sidebar({
    super.key,
    required this.store,
    required this.onOpenSettings,
  });

  @override
  Widget build(BuildContext context) {
    final pct = store.contextMax > 0
        ? (store.contextUsed / store.contextMax).clamp(0.0, 1.0)
        : 0.0;
    return Container(
      width: 270,
      color: AppColors.sidebar,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(18, 20, 18, 14),
            child: Row(
              children: [
                const _BrandMark(),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      const Text(
                        'ОРНИТ',
                        style: TextStyle(
                          color: AppColors.text,
                          fontSize: 15,
                          fontWeight: FontWeight.w700,
                          letterSpacing: 3.2,
                          height: 1.1,
                        ),
                      ),
                      const SizedBox(height: 3),
                      Text(
                        'голосовой ассистент',
                        style: TextStyle(
                          color: AppColors.textFaint,
                          fontSize: 10.5,
                          letterSpacing: 0.3,
                          height: 1.1,
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 2, 14, 12),
            child: _NewChatButton(onTap: store.newChat),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(20, 4, 18, 8),
            child: Row(
              children: [
                const Text(
                  'ИСТОРИЯ',
                  style: TextStyle(
                    color: AppColors.textFaint,
                    fontSize: 10.5,
                    fontWeight: FontWeight.w600,
                    letterSpacing: 1.6,
                  ),
                ),
                const Spacer(),
                Text(
                  '${store.chats.length}',
                  style: const TextStyle(
                    color: AppColors.textGhost,
                    fontSize: 11,
                    fontFamily: kMonoFont,
                  ),
                ),
              ],
            ),
          ),
          Expanded(
            child: store.chats.isEmpty
                ? const _EmptyHistory()
                : Scrollbar(
                    child: ListView.builder(
                      padding: const EdgeInsets.symmetric(horizontal: 8),
                      itemCount: store.chats.length,
                      itemBuilder: (context, i) {
                        final c = store.chats[i];
                        return _ChatTile(
                          chat: c,
                          active: c.id == store.activeChatId,
                          onTap: () => store.openChat(c.id),
                          onDelete: () => store.deleteChat(c.id),
                        );
                      },
                    ),
                  ),
          ),
          const Divider(height: 1, color: AppColors.borderSoft),
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 12, 14, 14),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                InkWell(
                  onTap: onOpenSettings,
                  borderRadius: BorderRadius.circular(10),
                  hoverColor: AppColors.hover,
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 9),
                    decoration: BoxDecoration(
                      color: AppColors.surface,
                      borderRadius: BorderRadius.circular(10),
                      border: Border.all(color: AppColors.border),
                    ),
                    child: Row(
                      children: [
                        const Icon(
                          Icons.memory_rounded,
                          size: 16,
                          color: AppColors.textDim,
                        ),
                        const SizedBox(width: 8),
                        Expanded(
                          child: Text(
                            store.modelChipLabel,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(
                              color: AppColors.textSoft,
                              fontSize: 12,
                              fontWeight: FontWeight.w500,
                            ),
                          ),
                        ),
                        if (store.model.startsWith('api:')) ...[
                          const SizedBox(width: 5),
                          Container(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 5,
                              vertical: 1.5,
                            ),
                            decoration: BoxDecoration(
                              borderRadius: BorderRadius.circular(4),
                              border: Border.all(color: AppColors.borderStrong),
                            ),
                            child: const Text(
                              'API',
                              style: TextStyle(
                                color: AppColors.textDim,
                                fontSize: 8.5,
                                fontWeight: FontWeight.w700,
                                letterSpacing: 0.5,
                              ),
                            ),
                          ),
                        ],
                        const SizedBox(width: 4),
                        const Icon(
                          Icons.unfold_more_rounded,
                          size: 14,
                          color: AppColors.textFaint,
                        ),
                      ],
                    ),
                  ),
                ),
                const SizedBox(height: 12),
                Row(
                  children: [
                    const Text(
                      'Контекст',
                      style: TextStyle(color: AppColors.textFaint, fontSize: 10.5),
                    ),
                    const Spacer(),
                    Text(
                      '${store.contextUsed} / ${store.contextMax}',
                      style: const TextStyle(
                        color: AppColors.textDim,
                        fontSize: 10.5,
                        fontFamily: kMonoFont,
                      ),
                    ),
                    const SizedBox(width: 6),
                    Text(
                      '${(pct * 100).round()}%',
                      style: const TextStyle(
                        color: AppColors.textFaint,
                        fontSize: 10.5,
                        fontFamily: kMonoFont,
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 6),
                ClipRRect(
                  borderRadius: BorderRadius.circular(2),
                  child: TweenAnimationBuilder<double>(
                    tween: Tween(begin: 0, end: pct),
                    duration: const Duration(milliseconds: 300),
                    builder: (context, v, _) => LinearProgressIndicator(
                      value: v,
                      minHeight: 3,
                      backgroundColor: const Color(0xFF222222),
                      valueColor: const AlwaysStoppedAnimation<Color>(AppColors.textDim),
                    ),
                  ),
                ),
                if (store.workspace.isNotEmpty) ...[
                  const SizedBox(height: 10),
                  Row(
                    children: [
                      const Icon(
                        Icons.folder_outlined,
                        size: 12,
                        color: AppColors.textGhost,
                      ),
                      const SizedBox(width: 6),
                      Expanded(
                        child: Tooltip(
                          message: store.workspace,
                          child: Text(
                            _shortenPath(store.workspace),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(
                              color: AppColors.textFaint,
                              fontSize: 10,
                              fontFamily: kMonoFont,
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }

  static String _shortenPath(String path) {
    final home = PlatformHome.path;
    if (home.isNotEmpty && path.startsWith(home)) {
      return '~${path.substring(home.length)}';
    }
    return path;
  }
}

class PlatformHome {
  static String get path {
    final env = Platform.environment['HOME'];
    return env ?? '';
  }
}

class _BrandMark extends StatelessWidget {
  const _BrandMark();

  @override
  Widget build(BuildContext context) {
    return Container(
      width: 36,
      height: 36,
      decoration: BoxDecoration(
        color: AppColors.surfaceHigh,
        borderRadius: BorderRadius.circular(11),
        border: Border.all(color: AppColors.borderStrong),
      ),
      child: const Center(
        child: SizedBox(
          width: 18,
          height: 18,
          child: CustomPaint(painter: _WaveLogoPainter()),
        ),
      ),
    );
  }
}

class _WaveLogoPainter extends CustomPainter {
  const _WaveLogoPainter();

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = AppColors.textSoft
      ..strokeWidth = 1.8
      ..strokeCap = StrokeCap.round;
    final heights = [6.0, 13.0, 18.0, 11.0, 15.0, 7.0];
    final gap = size.width / heights.length;
    for (var i = 0; i < heights.length; i++) {
      final x = gap * i + gap / 2;
      final h = heights[i] * (size.height / 18.0);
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

class _NewChatButton extends StatefulWidget {
  final VoidCallback onTap;

  const _NewChatButton({required this.onTap});

  @override
  State<_NewChatButton> createState() => _NewChatButtonState();
}

class _NewChatButtonState extends State<_NewChatButton> {
  bool _hover = false;

  @override
  Widget build(BuildContext context) {
    return MouseRegion(
      cursor: SystemMouseCursors.click,
      onEnter: (_) => setState(() => _hover = true),
      onExit: (_) => setState(() => _hover = false),
      child: GestureDetector(
        onTap: widget.onTap,
        behavior: HitTestBehavior.opaque,
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 140),
          height: 40,
          padding: const EdgeInsets.symmetric(horizontal: 12),
          decoration: BoxDecoration(
            color: _hover ? AppColors.hover : AppColors.surface,
            borderRadius: BorderRadius.circular(10),
            border: Border.all(
              color: _hover ? AppColors.borderStrong : AppColors.border,
            ),
          ),
          child: Row(
            children: [
              Icon(
                Icons.add_rounded,
                size: 18,
                color: _hover ? AppColors.text : AppColors.textSoft,
              ),
              const SizedBox(width: 8),
              const Text(
                'Новый диалог',
                style: TextStyle(
                  color: AppColors.textSoft,
                  fontSize: 13,
                  fontWeight: FontWeight.w500,
                ),
              ),
              const Spacer(),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                decoration: BoxDecoration(
                  borderRadius: BorderRadius.circular(4),
                  border: Border.all(color: AppColors.border),
                ),
                child: const Text(
                  'Ctrl R',
                  style: TextStyle(
                    color: AppColors.textFaint,
                    fontSize: 9.5,
                    fontFamily: kMonoFont,
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _EmptyHistory extends StatelessWidget {
  const _EmptyHistory();

  @override
  Widget build(BuildContext context) {
    return const Padding(
      padding: EdgeInsets.symmetric(horizontal: 24),
      child: Center(
        child: Text(
          'Здесь появятся ваши диалоги.\nНачните первый вопрос голосом\nили текстом.',
          textAlign: TextAlign.center,
          style: TextStyle(
            color: AppColors.textFaint,
            fontSize: 11.5,
            height: 1.55,
          ),
        ),
      ),
    );
  }
}

class _ChatTile extends StatefulWidget {
  final ChatSummary chat;
  final bool active;
  final VoidCallback onTap;
  final VoidCallback onDelete;

  const _ChatTile({
    required this.chat,
    required this.active,
    required this.onTap,
    required this.onDelete,
  });

  @override
  State<_ChatTile> createState() => _ChatTileState();
}

class _ChatTileState extends State<_ChatTile> {
  bool _hover = false;

  @override
  Widget build(BuildContext context) {
    final active = widget.active;
    return MouseRegion(
      cursor: SystemMouseCursors.click,
      onEnter: (_) => setState(() => _hover = true),
      onExit: (_) => setState(() => _hover = false),
      child: GestureDetector(
        onTap: widget.onTap,
        behavior: HitTestBehavior.opaque,
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 120),
          margin: const EdgeInsets.only(bottom: 3),
          decoration: BoxDecoration(
            color: active
                ? AppColors.active
                : (_hover ? AppColors.hover : Colors.transparent),
            borderRadius: BorderRadius.circular(9),
            border: Border.all(
              color: active ? AppColors.borderStrong : Colors.transparent,
            ),
          ),
          child: Row(
            children: [
              Container(
                width: 2.5,
                height: 30,
                margin: const EdgeInsets.only(left: 1),
                decoration: BoxDecoration(
                  color: active ? AppColors.textSoft : Colors.transparent,
                  borderRadius: BorderRadius.circular(2),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Padding(
                  padding: const EdgeInsets.symmetric(vertical: 9),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        widget.chat.title.isEmpty ? 'Диалог' : widget.chat.title,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          color: active ? AppColors.text : AppColors.textDim,
                          fontSize: 12.5,
                          fontWeight: active ? FontWeight.w500 : FontWeight.w400,
                          height: 1.25,
                        ),
                      ),
                      const SizedBox(height: 2),
                      Text(
                        '${widget.chat.count} сообщ.',
                        style: TextStyle(
                          color: active ? AppColors.textFaint : AppColors.textGhost,
                          fontSize: 10,
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              if (_hover || active)
                Tooltip(
                  message: 'Удалить диалог',
                  child: InkWell(
                    onTap: widget.onDelete,
                    borderRadius: BorderRadius.circular(6),
                    hoverColor: AppColors.border,
                    child: const Padding(
                      padding: EdgeInsets.all(6),
                      child: Icon(
                        Icons.close_rounded,
                        size: 14,
                        color: AppColors.textFaint,
                      ),
                    ),
                  ),
                ),
              const SizedBox(width: 5),
            ],
          ),
        ),
      ),
    );
  }
}
