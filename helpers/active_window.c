/*
 * active_window — список окон COSMIC (Wayland) через zcosmic_toplevel_info_v1.
 * Выводит JSON: {"windows":[{"app_id":..., "title":..., "active":true, "minimized":false}]}
 * Собирается автоматически из assistant_tools.py (gcc + libwayland-client).
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <wayland-client.h>
#include "cosmic-toplevel-info-client-protocol.h"

/* Заглушки для интерфейсов из других протоколов, упомянутых в сгенерированном коде. */
const struct wl_interface ext_foreign_toplevel_handle_v1_interface = {
    "ext_foreign_toplevel_handle_v1", 1, 0, NULL, 0, NULL
};
const struct wl_interface zcosmic_workspace_handle_v1_interface = {
    "zcosmic_workspace_handle_v1", 1, 0, NULL, 0, NULL
};
const struct wl_interface ext_workspace_handle_v1_interface = {
    "ext_workspace_handle_v1", 1, 0, NULL, 0, NULL
};

struct toplevel {
    struct zcosmic_toplevel_handle_v1 *handle;
    char *title;
    char *app_id;
    uint32_t state;
};

static struct toplevel *g_toplevels = NULL;
static int g_count = 0, g_cap = 0;
static struct zcosmic_toplevel_info_v1 *g_info = NULL;

static void on_closed(void *data, struct zcosmic_toplevel_handle_v1 *h) {}
static void on_done(void *data, struct zcosmic_toplevel_handle_v1 *h) {}
static void on_title(void *data, struct zcosmic_toplevel_handle_v1 *h, const char *title) {
    struct toplevel *t = data;
    free(t->title);
    t->title = title ? strdup(title) : NULL;
}
static void on_app_id(void *data, struct zcosmic_toplevel_handle_v1 *h, const char *app_id) {
    struct toplevel *t = data;
    free(t->app_id);
    t->app_id = app_id ? strdup(app_id) : NULL;
}
static void on_output_enter(void *data, struct zcosmic_toplevel_handle_v1 *h, struct wl_output *o) {}
static void on_output_leave(void *data, struct zcosmic_toplevel_handle_v1 *h, struct wl_output *o) {}
static void on_workspace_enter(void *data, struct zcosmic_toplevel_handle_v1 *h,
                               struct zcosmic_workspace_handle_v1 *w) {}
static void on_workspace_leave(void *data, struct zcosmic_toplevel_handle_v1 *h,
                               struct zcosmic_workspace_handle_v1 *w) {}
static void on_state(void *data, struct zcosmic_toplevel_handle_v1 *h, struct wl_array *arr) {
    struct toplevel *t = data;
    t->state = 0;
    uint32_t *p;
    wl_array_for_each(p, arr) {
        if (*p < 31) t->state |= (1u << (*p));
    }
}

static const struct zcosmic_toplevel_handle_v1_listener handle_listener = {
    .closed = on_closed,
    .done = on_done,
    .title = on_title,
    .app_id = on_app_id,
    .output_enter = on_output_enter,
    .output_leave = on_output_leave,
    .workspace_enter = on_workspace_enter,
    .workspace_leave = on_workspace_leave,
    .state = on_state,
};

static void on_toplevel(void *data, struct zcosmic_toplevel_info_v1 *info,
                        struct zcosmic_toplevel_handle_v1 *handle) {
    if (g_count == g_cap) {
        g_cap = g_cap ? g_cap * 2 : 16;
        g_toplevels = realloc(g_toplevels, (size_t)g_cap * sizeof(*g_toplevels));
        if (!g_toplevels) exit(3);
    }
    struct toplevel *t = &g_toplevels[g_count++];
    memset(t, 0, sizeof(*t));
    t->handle = handle;
    zcosmic_toplevel_handle_v1_add_listener(handle, &handle_listener, t);
}
static void on_finished(void *data, struct zcosmic_toplevel_info_v1 *info) {}

static const struct zcosmic_toplevel_info_v1_listener info_listener = {
    .toplevel = on_toplevel,
    .finished = on_finished,
};

static void on_global(void *data, struct wl_registry *registry, uint32_t name,
                      const char *iface, uint32_t version) {
    if (strcmp(iface, zcosmic_toplevel_info_v1_interface.name) == 0) {
        g_info = wl_registry_bind(registry, name, &zcosmic_toplevel_info_v1_interface, 1);
        zcosmic_toplevel_info_v1_add_listener(g_info, &info_listener, NULL);
    }
}
static void on_global_remove(void *data, struct wl_registry *registry, uint32_t name) {}
static const struct wl_registry_listener registry_listener = {
    .global = on_global,
    .global_remove = on_global_remove,
};

static void print_json_string(const char *s) {
    putchar('"');
    if (s) {
        for (; *s; s++) {
            unsigned char c = (unsigned char)*s;
            if (c == '"' || c == '\\') { putchar('\\'); putchar(c); }
            else if (c == '\n') fputs("\\n", stdout);
            else if (c == '\r') fputs("\\r", stdout);
            else if (c == '\t') fputs("\\t", stdout);
            else if (c < 0x20) printf("\\u%04x", c);
            else putchar(c);
        }
    }
    putchar('"');
}

int main(void) {
    struct wl_display *display = wl_display_connect(NULL);
    if (!display) {
        fprintf(stderr, "не удалось подключиться к Wayland-дисплею\n");
        return 1;
    }
    struct wl_registry *registry = wl_display_get_registry(display);
    wl_registry_add_listener(registry, &registry_listener, NULL);
    if (wl_display_roundtrip(display) < 0) return 2;
    if (!g_info) {
        fprintf(stderr, "композитор не поддерживает zcosmic_toplevel_info_v1\n");
        return 2;
    }
    /* начальные свойства окон приходят после привязки */
    if (wl_display_roundtrip(display) < 0) return 2;
    wl_display_roundtrip(display);
    printf("{\"windows\":[");
    for (int i = 0; i < g_count; i++) {
        if (i) putchar(',');
        printf("{\"app_id\":");
        print_json_string(g_toplevels[i].app_id);
        printf(",\"title\":");
        print_json_string(g_toplevels[i].title);
        printf(",\"active\":%s", (g_toplevels[i].state & (1u << 2)) ? "true" : "false");
        printf(",\"minimized\":%s}", (g_toplevels[i].state & (1u << 1)) ? "true" : "false");
    }
    printf("]}\n");
    wl_display_disconnect(display);
    return 0;
}
