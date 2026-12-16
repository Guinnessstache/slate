// slate-toplevels: tiny bridge between the Slate shell and the Wayland
// compositor's window list (wlr-foreign-toplevel-management).
//
// stdout, one JSON object per line:
//   {"ev":"win","id":3,"app":"chromium","title":"Inbox","act":1,"min":0,"max":1,"full":0}
//   {"ev":"gone","id":3}
//   {"ev":"ready"}            after the first full listing
// stdin, one command per line:
//   activate <id> | minimize <id> | unminimize <id> | maximize <id> | close <id>
//
// MIT licence, part of Slate.
#define _GNU_SOURCE
#include <errno.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wayland-client.h>
#include "wlr-foreign-toplevel-management-unstable-v1-client-protocol.h"

struct win {
	struct zwlr_foreign_toplevel_handle_v1 *h;
	unsigned id;
	char *app, *title;
	int act, min, max, full;
	struct win *next;
};

static struct wl_seat *seat;
static struct zwlr_foreign_toplevel_manager_v1 *mgr;
static struct win *wins;
static unsigned next_id = 1;

static void put_json_str(const char *s) {
	putchar('"');
	for (const unsigned char *p = (const unsigned char *)(s ? s : ""); *p; p++) {
		if (*p == '"' || *p == '\\') printf("\\%c", *p);
		else if (*p < 0x20) printf("\\u%04x", *p);
		else putchar(*p);
	}
	putchar('"');
}

static void emit(struct win *w) {
	printf("{\"ev\":\"win\",\"id\":%u,\"app\":", w->id);
	put_json_str(w->app);
	printf(",\"title\":");
	put_json_str(w->title);
	printf(",\"act\":%d,\"min\":%d,\"max\":%d,\"full\":%d}\n", w->act, w->min, w->max, w->full);
	fflush(stdout);
}

static void h_title(void *d, struct zwlr_foreign_toplevel_handle_v1 *h, const char *t) {
	struct win *w = d; free(w->title); w->title = strdup(t);
}
static void h_app(void *d, struct zwlr_foreign_toplevel_handle_v1 *h, const char *a) {
	struct win *w = d; free(w->app); w->app = strdup(a);
}
static void h_out_enter(void *d, struct zwlr_foreign_toplevel_handle_v1 *h, struct wl_output *o) {}
static void h_out_leave(void *d, struct zwlr_foreign_toplevel_handle_v1 *h, struct wl_output *o) {}
static void h_state(void *d, struct zwlr_foreign_toplevel_handle_v1 *h, struct wl_array *st) {
	struct win *w = d; uint32_t *s;
	w->act = w->min = w->max = w->full = 0;
	wl_array_for_each(s, st) {
		if (*s == ZWLR_FOREIGN_TOPLEVEL_HANDLE_V1_STATE_ACTIVATED) w->act = 1;
		else if (*s == ZWLR_FOREIGN_TOPLEVEL_HANDLE_V1_STATE_MINIMIZED) w->min = 1;
		else if (*s == ZWLR_FOREIGN_TOPLEVEL_HANDLE_V1_STATE_MAXIMIZED) w->max = 1;
		else if (*s == ZWLR_FOREIGN_TOPLEVEL_HANDLE_V1_STATE_FULLSCREEN) w->full = 1;
	}
}
static void h_done(void *d, struct zwlr_foreign_toplevel_handle_v1 *h) { emit(d); }
static void h_closed(void *d, struct zwlr_foreign_toplevel_handle_v1 *h) {
	struct win *w = d, **pp;
	printf("{\"ev\":\"gone\",\"id\":%u}\n", w->id); fflush(stdout);
	for (pp = &wins; *pp; pp = &(*pp)->next) if (*pp == w) { *pp = w->next; break; }
	zwlr_foreign_toplevel_handle_v1_destroy(h);
	free(w->app); free(w->title); free(w);
}
static void h_parent(void *d, struct zwlr_foreign_toplevel_handle_v1 *h,
		struct zwlr_foreign_toplevel_handle_v1 *p) {}

static const struct zwlr_foreign_toplevel_handle_v1_listener h_lis = {
	.title = h_title, .app_id = h_app, .output_enter = h_out_enter,
	.output_leave = h_out_leave, .state = h_state, .done = h_done,
	.closed = h_closed, .parent = h_parent,
};

static void m_toplevel(void *d, struct zwlr_foreign_toplevel_manager_v1 *m,
		struct zwlr_foreign_toplevel_handle_v1 *h) {
	struct win *w = calloc(1, sizeof *w);
	if (!w) exit(1);
	w->h = h; w->id = next_id++; w->next = wins; wins = w;
	zwlr_foreign_toplevel_handle_v1_add_listener(h, &h_lis, w);
}
static void m_finished(void *d, struct zwlr_foreign_toplevel_manager_v1 *m) { exit(0); }
static const struct zwlr_foreign_toplevel_manager_v1_listener m_lis = {
	.toplevel = m_toplevel, .finished = m_finished,
};

static void reg_global(void *d, struct wl_registry *r, uint32_t name, const char *iface, uint32_t ver) {
	if (!strcmp(iface, zwlr_foreign_toplevel_manager_v1_interface.name)) {
		mgr = wl_registry_bind(r, name, &zwlr_foreign_toplevel_manager_v1_interface, ver < 3 ? ver : 3);
		zwlr_foreign_toplevel_manager_v1_add_listener(mgr, &m_lis, NULL);
	} else if (!strcmp(iface, wl_seat_interface.name) && !seat) {
		seat = wl_registry_bind(r, name, &wl_seat_interface, 1);
	}
}
static void reg_remove(void *d, struct wl_registry *r, uint32_t name) {}
static const struct wl_registry_listener reg_lis = { reg_global, reg_remove };

static void command(char *line) {
	char cmd[32]; unsigned id; struct win *w;
	if (sscanf(line, "%31s %u", cmd, &id) != 2) return;
	for (w = wins; w && w->id != id; w = w->next) ;
	if (!w) return;
	if (!strcmp(cmd, "activate")) {
		zwlr_foreign_toplevel_handle_v1_unset_minimized(w->h);
		if (seat) zwlr_foreign_toplevel_handle_v1_activate(w->h, seat);
	} else if (!strcmp(cmd, "minimize")) zwlr_foreign_toplevel_handle_v1_set_minimized(w->h);
	else if (!strcmp(cmd, "unminimize")) zwlr_foreign_toplevel_handle_v1_unset_minimized(w->h);
	else if (!strcmp(cmd, "maximize")) zwlr_foreign_toplevel_handle_v1_set_maximized(w->h);
	else if (!strcmp(cmd, "close")) zwlr_foreign_toplevel_handle_v1_close(w->h);
}

int main(void) {
	struct wl_display *dpy = wl_display_connect(NULL);
	if (!dpy) { fprintf(stderr, "slate-toplevels: no Wayland display\n"); return 1; }
	struct wl_registry *reg = wl_display_get_registry(dpy);
	wl_registry_add_listener(reg, &reg_lis, NULL);
	wl_display_roundtrip(dpy);
	if (!mgr) { fprintf(stderr, "slate-toplevels: compositor has no foreign-toplevel support\n"); return 2; }
	wl_display_roundtrip(dpy);
	wl_display_roundtrip(dpy);
	puts("{\"ev\":\"ready\"}"); fflush(stdout);

	char buf[4096]; size_t len = 0;
	struct pollfd fds[2] = {
		{ .fd = wl_display_get_fd(dpy), .events = POLLIN },
		{ .fd = STDIN_FILENO, .events = POLLIN },
	};
	for (;;) {
		while (wl_display_prepare_read(dpy) != 0) wl_display_dispatch_pending(dpy);
		wl_display_flush(dpy);
		if (poll(fds, 2, -1) < 0) {
			wl_display_cancel_read(dpy);
			if (errno == EINTR) continue;
			return 1;
		}
		if (fds[0].revents & POLLIN) wl_display_read_events(dpy);
		else wl_display_cancel_read(dpy);
		wl_display_dispatch_pending(dpy);
		if (fds[0].revents & (POLLERR | POLLHUP)) return 0;
		if (fds[1].revents & (POLLIN | POLLHUP)) {
			ssize_t n = read(STDIN_FILENO, buf + len, sizeof buf - 1 - len);
			if (n <= 0) return 0; // shell went away
			len += n; buf[len] = 0;
			char *s = buf, *nl;
			while ((nl = strchr(s, '\n'))) { *nl = 0; command(s); s = nl + 1; }
			len = strlen(s); memmove(buf, s, len + 1);
			if (len >= sizeof buf - 1) len = 0;
			wl_display_flush(dpy);
		}
	}
}
