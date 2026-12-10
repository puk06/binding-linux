/*
 * binding-linux OpenXR action injection layer.
 *
 * This layer lets an external daemon override OpenXR action state.  It was
 * written for the WiVRn/xrizer stack, where OpenVR games such as VRChat are
 * translated to OpenXR actions.  It only intercepts a small set of core
 * functions and is deliberately fail-open: if anything goes wrong, the game
 * keeps using the runtime's normal action data.
 *
 * SPDX-License-Identifier: MIT
 */

#define _GNU_SOURCE

#include <openxr/openxr.h>
#include <openxr/openxr_loader_negotiation.h>

#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define LAYER_NAME "XR_APILAYER_binding_linux"
#define LAYER_EXPORT __attribute__((visibility("default")))

#define MAX_SUBACTIONS 8
#define MAX_PATH_STR 256
#define MAX_APP_NAME 256
#define DEFAULT_LAYER_SOCKET "binding-linux-layer"

/* ------------------------------------------------------------------ */
/* Data                                                               */
/* ------------------------------------------------------------------ */

typedef struct InjectSlot {
    XrPath path;
    char path_str[MAX_PATH_STR];

    bool set;
    bool bool_value;
    float float_value;
    XrVector2f vec2_value;

    bool changed_this_sync;
    bool latched;
    bool release_pending;
    bool release_next_sync;
    bool clear_next_sync;
    uint64_t clear_after_time;

    XrTime last_change_time;
} InjectSlot;

typedef struct ActionInfo {
    XrAction handle;
    XrActionSet set;

    char set_name[XR_MAX_ACTION_SET_NAME_SIZE];
    char name[XR_MAX_ACTION_NAME_SIZE];
    char localized[XR_MAX_LOCALIZED_ACTION_NAME_SIZE];
    XrActionType type;

    InjectSlot slots[MAX_SUBACTIONS];
    uint32_t slot_count;
} ActionInfo;

typedef struct SetInfo {
    XrActionSet handle;
    char name[XR_MAX_ACTION_SET_NAME_SIZE];
} SetInfo;

/* ------------------------------------------------------------------ */
/* Globals                                                            */
/* ------------------------------------------------------------------ */

static XrInstance g_instance = XR_NULL_HANDLE;
static PFN_xrGetInstanceProcAddr g_next_gipa = NULL;

static PFN_xrCreateActionSet g_next_create_action_set = NULL;
static PFN_xrDestroyActionSet g_next_destroy_action_set = NULL;
static PFN_xrCreateAction g_next_create_action = NULL;
static PFN_xrDestroyAction g_next_destroy_action = NULL;
static PFN_xrSyncActions g_next_sync_actions = NULL;
static PFN_xrGetActionStateBoolean g_next_get_bool = NULL;
static PFN_xrGetActionStateFloat g_next_get_float = NULL;
static PFN_xrGetActionStateVector2f g_next_get_vec2 = NULL;
static PFN_xrPathToString g_next_path_to_string = NULL;
static PFN_xrDestroyInstance g_next_destroy_instance = NULL;

static ActionInfo *g_actions = NULL;
static size_t g_action_count = 0;
static size_t g_action_cap = 0;
static SetInfo *g_sets = NULL;
static size_t g_set_count = 0;
static size_t g_set_cap = 0;

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;

static pthread_t g_ipc_thread;
static pthread_mutex_t g_ipc_write_lock = PTHREAD_MUTEX_INITIALIZER;
static volatile bool g_running = false;
static bool g_ipc_thread_started = false;
static int g_ipc_fd = -1;
static char g_layer_socket[108] = DEFAULT_LAYER_SOCKET;

static char g_app_name[MAX_APP_NAME] = "unknown";
static char g_exe_path[PATH_MAX] = "";

/* ------------------------------------------------------------------ */
/* Small helpers                                                      */
/* ------------------------------------------------------------------ */

static bool debug_enabled(void)
{
    static int cached = -1;
    if (cached < 0) {
        const char *v = getenv("BINDING_LINUX_DEBUG");
        cached = (v && *v && strcmp(v, "0") != 0) ? 1 : 0;
    }
    return cached != 0;
}

#define LOG_DEBUG(...)                                                        \
    do {                                                                      \
        if (debug_enabled()) {                                                \
            fprintf(stderr, "[binding-linux-layer] ");                        \
            fprintf(stderr, __VA_ARGS__);                                     \
            fprintf(stderr, "\n");                                            \
        }                                                                     \
    } while (0)

static void url_encode(const char *src, char *dst, size_t dst_size)
{
    static const char hex[] = "0123456789ABCDEF";
    size_t j = 0;

    if (dst_size == 0) {
        return;
    }
    if (src == NULL) {
        src = "";
    }

    for (const unsigned char *p = (const unsigned char *)src; *p != 0; p++) {
        const unsigned char c = *p;
        if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
            (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' ||
            c == '~') {
            if (j + 1 < dst_size) {
                dst[j++] = (char)c;
            }
        } else {
            if (j + 3 < dst_size) {
                dst[j++] = '%';
                dst[j++] = hex[c >> 4];
                dst[j++] = hex[c & 0x0f];
            }
        }
    }
    dst[j < dst_size ? j : dst_size - 1] = '\0';
}

static uint64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static char type_char(XrActionType type)
{
    switch (type) {
    case XR_ACTION_TYPE_BOOLEAN_INPUT:
        return 'b';
    case XR_ACTION_TYPE_FLOAT_INPUT:
        return 'f';
    case XR_ACTION_TYPE_VECTOR2F_INPUT:
        return 'v';
    default:
        return 'o';
    }
}

/* ------------------------------------------------------------------ */
/* IPC                                                                */
/* ------------------------------------------------------------------ */

static int ipc_connect(void)
{
    int fd;
    struct sockaddr_un addr;
    const char *env = getenv("BINDING_LINUX_LAYER_SOCKET");

    if (env && *env) {
        snprintf(g_layer_socket, sizeof(g_layer_socket), "%s", env);
    }

    fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) {
        return -1;
    }

    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;

    socklen_t addr_len;
    if (g_layer_socket[0] == '/') {
        snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", g_layer_socket);
        addr_len = (socklen_t)(offsetof(struct sockaddr_un, sun_path) +
                               strlen(addr.sun_path) + 1);
    } else {
        /* Linux abstract namespace. */
        size_t max = sizeof(addr.sun_path) - 2;
        size_t len = strnlen(g_layer_socket, max);
        addr.sun_path[0] = '\0';
        memcpy(addr.sun_path + 1, g_layer_socket, len);
        addr.sun_path[len + 1] = '\0';
        addr_len = (socklen_t)(offsetof(struct sockaddr_un, sun_path) + 1 + len);
    }

    if (connect(fd, (struct sockaddr *)&addr, addr_len) < 0) {
        close(fd);
        return -1;
    }

    /* Do not let a wedged daemon stall the game for long. */
    struct timeval tv = {.tv_sec = 0, .tv_usec = 200000};
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    return fd;
}

static void ipc_send_raw(const char *line)
{
    int fd;

    pthread_mutex_lock(&g_ipc_write_lock);
    fd = g_ipc_fd;
    if (fd >= 0) {
        size_t len = strlen(line);
        size_t off = 0;
        while (off < len) {
            ssize_t n = send(fd, line + off, len - off, MSG_NOSIGNAL);
            if (n < 0) {
                if (errno == EINTR) {
                    continue;
                }
                break;
            }
            if (n == 0) {
                break;
            }
            off += (size_t)n;
        }
    }
    pthread_mutex_unlock(&g_ipc_write_lock);
}

static void ipc_send_hello(void)
{
    char app[sizeof(g_app_name) * 3 + 1];
    char exe[sizeof(g_exe_path) * 3 + 1];
    char line[sizeof(app) + sizeof(exe) + 64];

    url_encode(g_app_name, app, sizeof(app));
    url_encode(g_exe_path, exe, sizeof(exe));

    snprintf(line, sizeof(line), "HELLO\t1\t%d\t%s\t%s\n", (int)getpid(), app,
             exe);
    ipc_send_raw(line);
}

static void ipc_send_action_metadata(const ActionInfo *a)
{
    char set[XR_MAX_ACTION_SET_NAME_SIZE * 3 + 1];
    char name[XR_MAX_ACTION_NAME_SIZE * 3 + 1];
    char localized[XR_MAX_LOCALIZED_ACTION_NAME_SIZE * 3 + 1];
    char subs[MAX_SUBACTIONS * (MAX_PATH_STR * 3 + 1) + 1];
    char line[8192];
    size_t pos = 0;

    url_encode(a->set_name, set, sizeof(set));
    url_encode(a->name, name, sizeof(name));
    url_encode(a->localized, localized, sizeof(localized));

    subs[0] = '\0';
    for (uint32_t i = 1; i < a->slot_count; i++) {
        char enc[MAX_PATH_STR * 3 + 1];
        url_encode(a->slots[i].path_str, enc, sizeof(enc));
        if (pos > 0 && pos + 1 < sizeof(subs)) {
            subs[pos++] = ',';
        }
        size_t n = strlen(enc);
        if (pos + n + 1 < sizeof(subs)) {
            memcpy(subs + pos, enc, n);
            pos += n;
            subs[pos] = '\0';
        }
    }

    snprintf(line, sizeof(line), "ACTION\t%llx\t%c\t%s\t%s\t%s\t%s\n",
             (unsigned long long)a->handle, type_char(a->type), set, name,
             localized, subs);
    ipc_send_raw(line);
}

static void ipc_send_all_actions(void)
{
    pthread_mutex_lock(&g_lock);
    for (size_t i = 0; i < g_action_count; i++) {
        ipc_send_action_metadata(&g_actions[i]);
    }
    pthread_mutex_unlock(&g_lock);
}

static ActionInfo *find_action_locked(XrAction handle)
{
    for (size_t i = 0; i < g_action_count; i++) {
        if (g_actions[i].handle == handle) {
            return &g_actions[i];
        }
    }
    return NULL;
}

static SetInfo *find_set_locked(XrActionSet handle)
{
    for (size_t i = 0; i < g_set_count; i++) {
        if (g_sets[i].handle == handle) {
            return &g_sets[i];
        }
    }
    return NULL;
}

static InjectSlot *find_slot_locked(ActionInfo *a, const char *subaction)
{
    if (subaction == NULL || *subaction == '\0' || strcmp(subaction, "null") == 0) {
        return &a->slots[0];
    }

    if (strcmp(subaction, "left") == 0) {
        for (uint32_t i = 0; i < a->slot_count; i++) {
            if (strcmp(a->slots[i].path_str, "/user/hand/left") == 0) {
                return &a->slots[i];
            }
        }
        return &a->slots[0];
    }

    if (strcmp(subaction, "right") == 0) {
        for (uint32_t i = 0; i < a->slot_count; i++) {
            if (strcmp(a->slots[i].path_str, "/user/hand/right") == 0) {
                return &a->slots[i];
            }
        }
        return &a->slots[0];
    }

    for (uint32_t i = 0; i < a->slot_count; i++) {
        if (strcmp(a->slots[i].path_str, subaction) == 0) {
            return &a->slots[i];
        }
    }

    return &a->slots[0];
}

static void mark_changed(InjectSlot *s)
{
    /* Keep this visible until the game actually reads the action.  xrizer
     * calls xrSyncActions from its own frame thread as well as from the
     * game's UpdateActionState, so clearing the flag in xrSyncActions would
     * lose the press edge. */
    s->changed_this_sync = true;
}

static void slot_set_bool(InjectSlot *s, bool value)
{
    s->set = true;
    s->clear_next_sync = false;
    s->last_change_time = 0;

    if (value) {
        s->bool_value = true;
        s->latched = false;
        s->release_pending = false;
        s->release_next_sync = false;
        s->clear_after_time = 0;
        mark_changed(s);
        return;
    }

    if (s->bool_value && !s->latched) {
        /* The app has not seen the press yet; keep it for one sync. */
        s->release_pending = true;
        return;
    }

    s->bool_value = false;
    s->latched = false;
    s->release_pending = false;
    s->release_next_sync = false;
    s->clear_after_time = now_ns() + 100000000ull;
    mark_changed(s);
}

static void slot_set_float(InjectSlot *s, float value)
{
    s->set = true;
    s->float_value = value;
    s->clear_after_time = value == 0.0f ? now_ns() + 100000000ull : 0;
    s->last_change_time = 0;
    mark_changed(s);
}

static void slot_set_vec2(InjectSlot *s, float x, float y)
{
    s->set = true;
    s->vec2_value.x = x;
    s->vec2_value.y = y;
    s->clear_after_time =
        (x == 0.0f && y == 0.0f) ? now_ns() + 100000000ull : 0;
    s->last_change_time = 0;
    mark_changed(s);
}

static void handle_ipc_command(char *line)
{
    char *tokens[10];
    int count = 0;
    char *save = NULL;

    for (char *tok = strtok_r(line, "\t", &save);
         tok != NULL && count < (int)(sizeof(tokens) / sizeof(tokens[0]));
         tok = strtok_r(NULL, "\t", &save)) {
        tokens[count++] = tok;
    }

    if (count == 0) {
        return;
    }

    if (strcmp(tokens[0], "PING") == 0) {
        ipc_send_raw("PONG\n");
        return;
    }

    if (strcmp(tokens[0], "CLEAR") == 0 && count >= 2) {
        char *end = NULL;
        XrAction handle = (XrAction)strtoull(tokens[1], &end, 16);
        const char *sub = (count >= 3) ? tokens[2] : "null";

        pthread_mutex_lock(&g_lock);
        ActionInfo *a = find_action_locked(handle);
        if (a != NULL) {
            InjectSlot *s = find_slot_locked(a, sub);
            if (s != NULL) {
                memset(s, 0, sizeof(*s));
            }
        }
        pthread_mutex_unlock(&g_lock);
        return;
    }

    if (strcmp(tokens[0], "SET") != 0 || count < 4) {
        return;
    }

    char *end = NULL;
    XrAction handle = (XrAction)strtoull(tokens[1], &end, 16);
    const char *kind = tokens[2];

    pthread_mutex_lock(&g_lock);
    ActionInfo *a = find_action_locked(handle);
    if (a == NULL) {
        pthread_mutex_unlock(&g_lock);
        return;
    }

    if (strcmp(kind, "b") == 0 && count >= 5) {
        bool value = atoi(tokens[3]) != 0;
        const char *sub = tokens[4];
        LOG_DEBUG("SET %s bool=%d sub=%s", a->name, (int)value, sub);
        if (strcmp(sub, "any") == 0) {
            for (uint32_t i = 0; i < a->slot_count; i++) {
                slot_set_bool(&a->slots[i], value);
            }
        } else {
            slot_set_bool(find_slot_locked(a, sub), value);
        }
    } else if (strcmp(kind, "f") == 0 && count >= 5) {
        float value = strtof(tokens[3], NULL);
        const char *sub = tokens[4];
        if (strcmp(sub, "any") == 0) {
            for (uint32_t i = 0; i < a->slot_count; i++) {
                slot_set_float(&a->slots[i], value);
            }
        } else {
            slot_set_float(find_slot_locked(a, sub), value);
        }
    } else if (strcmp(kind, "v") == 0 && count >= 6) {
        float x = strtof(tokens[3], NULL);
        float y = strtof(tokens[4], NULL);
        const char *sub = tokens[5];
        if (strcmp(sub, "any") == 0) {
            for (uint32_t i = 0; i < a->slot_count; i++) {
                slot_set_vec2(&a->slots[i], x, y);
            }
        } else {
            slot_set_vec2(find_slot_locked(a, sub), x, y);
        }
    }

    pthread_mutex_unlock(&g_lock);
}

static void clear_all_injections(void)
{
    pthread_mutex_lock(&g_lock);
    for (size_t i = 0; i < g_action_count; i++) {
        for (uint32_t j = 0; j < g_actions[i].slot_count; j++) {
            if (g_actions[i].slots[j].set) {
                memset(&g_actions[i].slots[j], 0,
                       sizeof(g_actions[i].slots[j]));
            }
        }
    }
    pthread_mutex_unlock(&g_lock);
}

static void *ipc_thread_main(void *arg)
{
    (void)arg;

    while (g_running) {
        int fd = ipc_connect();
        if (fd < 0) {
            struct timespec ts = {.tv_sec = 0, .tv_nsec = 500000000};
            nanosleep(&ts, NULL);
            continue;
        }

        pthread_mutex_lock(&g_ipc_write_lock);
        g_ipc_fd = fd;
        pthread_mutex_unlock(&g_ipc_write_lock);

        LOG_DEBUG("connected to daemon on %s", g_layer_socket);
        ipc_send_hello();
        ipc_send_all_actions();

        char buf[16384];
        size_t used = 0;

        while (g_running) {
            ssize_t n = recv(fd, buf + used, sizeof(buf) - used - 1, 0);
            if (n < 0) {
                if (errno == EINTR) {
                    continue;
                }
                break;
            }
            if (n == 0) {
                break;
            }

            used += (size_t)n;
            buf[used] = '\0';

            char *start = buf;
            char *nl;
            while ((nl = strchr(start, '\n')) != NULL) {
                *nl = '\0';
                handle_ipc_command(start);
                start = nl + 1;
            }

            size_t remaining = strlen(start);
            if (remaining > 0) {
                memmove(buf, start, remaining + 1);
            }
            used = remaining;

            if (used >= sizeof(buf) - 1) {
                used = 0;
            }
        }

        pthread_mutex_lock(&g_ipc_write_lock);
        if (g_ipc_fd == fd) {
            g_ipc_fd = -1;
        }
        pthread_mutex_unlock(&g_ipc_write_lock);
        close(fd);

        /* A lost daemon must never leave a synthetic button held down. */
        clear_all_injections();

        if (g_running) {
            struct timespec ts = {.tv_sec = 0, .tv_nsec = 500000000};
            nanosleep(&ts, NULL);
        }
    }

    return NULL;
}

static void ipc_start(void)
{
    if (g_ipc_thread_started) {
        return;
    }

    g_running = true;
    if (pthread_create(&g_ipc_thread, NULL, ipc_thread_main, NULL) != 0) {
        g_running = false;
        LOG_DEBUG("could not create IPC thread");
        return;
    }
    g_ipc_thread_started = true;
}

static void ipc_stop(void)
{
    if (!g_ipc_thread_started) {
        return;
    }

    g_running = false;

    pthread_mutex_lock(&g_ipc_write_lock);
    if (g_ipc_fd >= 0) {
        shutdown(g_ipc_fd, SHUT_RDWR);
    }
    pthread_mutex_unlock(&g_ipc_write_lock);

    pthread_join(g_ipc_thread, NULL);
    g_ipc_thread_started = false;

    pthread_mutex_lock(&g_ipc_write_lock);
    g_ipc_fd = -1;
    pthread_mutex_unlock(&g_ipc_write_lock);
}

/* ------------------------------------------------------------------ */
/* Instance / action tracking                                         */
/* ------------------------------------------------------------------ */

static bool ensure_action_capacity(size_t need)
{
    if (need <= g_action_cap) {
        return true;
    }
    size_t cap = g_action_cap == 0 ? 64 : g_action_cap * 2;
    while (cap < need) {
        cap *= 2;
    }
    ActionInfo *p = realloc(g_actions, cap * sizeof(*p));
    if (p == NULL) {
        return false;
    }
    g_actions = p;
    g_action_cap = cap;
    return true;
}

static bool ensure_set_capacity(size_t need)
{
    if (need <= g_set_cap) {
        return true;
    }
    size_t cap = g_set_cap == 0 ? 16 : g_set_cap * 2;
    while (cap < need) {
        cap *= 2;
    }
    SetInfo *p = realloc(g_sets, cap * sizeof(*p));
    if (p == NULL) {
        return false;
    }
    g_sets = p;
    g_set_cap = cap;
    return true;
}

static void remove_action_locked(XrAction handle)
{
    for (size_t i = 0; i < g_action_count; i++) {
        if (g_actions[i].handle == handle) {
            if (i + 1 < g_action_count) {
                memmove(&g_actions[i], &g_actions[i + 1],
                        (g_action_count - i - 1) * sizeof(g_actions[0]));
            }
            g_action_count--;
            return;
        }
    }
}

static void remove_set_locked(XrActionSet handle)
{
    for (size_t i = 0; i < g_set_count; i++) {
        if (g_sets[i].handle == handle) {
            if (i + 1 < g_set_count) {
                memmove(&g_sets[i], &g_sets[i + 1],
                        (g_set_count - i - 1) * sizeof(g_sets[0]));
            }
            g_set_count--;
            return;
        }
    }
}

/* ------------------------------------------------------------------ */
/* OpenXR wrappers                                                    */
/* ------------------------------------------------------------------ */

static XrResult XRAPI_CALL layer_xrCreateActionSet(
    XrInstance instance, const XrActionSetCreateInfo *createInfo,
    XrActionSet *actionSet)
{
    XrResult result = XR_ERROR_FUNCTION_UNSUPPORTED;
    if (g_next_create_action_set == NULL) {
        return result;
    }

    result = g_next_create_action_set(instance, createInfo, actionSet);
    if (XR_FAILED(result)) {
        return result;
    }

    pthread_mutex_lock(&g_lock);
    if (ensure_set_capacity(g_set_count + 1)) {
        SetInfo *s = &g_sets[g_set_count++];
        memset(s, 0, sizeof(*s));
        s->handle = *actionSet;
        snprintf(s->name, sizeof(s->name), "%s", createInfo->actionSetName);
    }
    pthread_mutex_unlock(&g_lock);

    return result;
}

static XrResult XRAPI_CALL layer_xrDestroyActionSet(XrActionSet actionSet)
{
    if (g_next_destroy_action_set == NULL) {
        return XR_ERROR_FUNCTION_UNSUPPORTED;
    }

    pthread_mutex_lock(&g_lock);
    remove_set_locked(actionSet);
    pthread_mutex_unlock(&g_lock);

    return g_next_destroy_action_set(actionSet);
}

static XrResult XRAPI_CALL layer_xrCreateAction(
    XrActionSet actionSet, const XrActionCreateInfo *createInfo,
    XrAction *action)
{
    if (g_next_create_action == NULL) {
        return XR_ERROR_FUNCTION_UNSUPPORTED;
    }

    XrResult result = g_next_create_action(actionSet, createInfo, action);
    if (XR_FAILED(result)) {
        return result;
    }

    ActionInfo a;
    memset(&a, 0, sizeof(a));
    a.handle = *action;
    a.set = actionSet;
    a.type = createInfo->actionType;
    snprintf(a.name, sizeof(a.name), "%s", createInfo->actionName);
    snprintf(a.localized, sizeof(a.localized), "%s",
             createInfo->localizedActionName);

    a.slots[0].path = XR_NULL_PATH;
    a.slots[0].path_str[0] = '\0';
    a.slot_count = 1;

    for (uint32_t i = 0;
         i < createInfo->countSubactionPaths && a.slot_count < MAX_SUBACTIONS;
         i++) {
        char buf[MAX_PATH_STR];
        uint32_t len = 0;
        XrPath path = createInfo->subactionPaths[i];

        if (g_next_path_to_string != NULL &&
            XR_SUCCEEDED(g_next_path_to_string(g_instance, path, sizeof(buf),
                                               &len, buf))) {
            a.slots[a.slot_count].path = path;
            snprintf(a.slots[a.slot_count].path_str,
                     sizeof(a.slots[a.slot_count].path_str), "%s", buf);
            a.slot_count++;
        }
    }

    pthread_mutex_lock(&g_lock);
    SetInfo *set = find_set_locked(actionSet);
    if (set != NULL) {
        snprintf(a.set_name, sizeof(a.set_name), "%s", set->name);
    }
    if (ensure_action_capacity(g_action_count + 1)) {
        g_actions[g_action_count++] = a;
    }
    pthread_mutex_unlock(&g_lock);

    ipc_send_action_metadata(&a);
    return result;
}

static XrResult XRAPI_CALL layer_xrDestroyAction(XrAction action)
{
    if (g_next_destroy_action == NULL) {
        return XR_ERROR_FUNCTION_UNSUPPORTED;
    }

    pthread_mutex_lock(&g_lock);
    remove_action_locked(action);
    pthread_mutex_unlock(&g_lock);

    return g_next_destroy_action(action);
}

static XrResult XRAPI_CALL layer_xrSyncActions(
    XrSession session, const XrActionsSyncInfo *syncInfo)
{
    if (g_next_sync_actions == NULL) {
        return XR_ERROR_FUNCTION_UNSUPPORTED;
    }

    XrResult result = g_next_sync_actions(session, syncInfo);
    if (XR_FAILED(result)) {
        return result;
    }

    pthread_mutex_lock(&g_lock);
    for (size_t i = 0; i < g_action_count; i++) {
        ActionInfo *a = &g_actions[i];
        for (uint32_t j = 0; j < a->slot_count; j++) {
            InjectSlot *s = &a->slots[j];
            if (!s->set) {
                continue;
            }

            if (a->type == XR_ACTION_TYPE_BOOLEAN_INPUT) {
                if (s->bool_value) {
                    s->latched = true;
                }

                if (s->release_pending && s->latched && s->bool_value) {
                    s->release_pending = false;
                    s->release_next_sync = true;
                }

                if (s->release_next_sync) {
                    s->bool_value = false;
                    s->release_next_sync = false;
                    s->latched = false;
                    s->clear_after_time = now_ns() + 100000000ull;
                    mark_changed(s);
                }
            }

            if (s->clear_after_time != 0 &&
                now_ns() >= s->clear_after_time) {
                memset(s, 0, sizeof(*s));
            }
        }
    }
    pthread_mutex_unlock(&g_lock);

    return result;
}

static InjectSlot *select_slot_locked(ActionInfo *a, XrPath subactionPath)
{
    if (subactionPath == XR_NULL_PATH) {
        if (a->slots[0].set) {
            return &a->slots[0];
        }
        for (uint32_t i = 1; i < a->slot_count; i++) {
            if (a->slots[i].set) {
                return &a->slots[i];
            }
        }
        return NULL;
    }

    for (uint32_t i = 0; i < a->slot_count; i++) {
        if (a->slots[i].path == subactionPath) {
            if (a->slots[i].set) {
                return &a->slots[i];
            }
            break;
        }
    }

    if (a->slots[0].set) {
        return &a->slots[0];
    }
    return NULL;
}

static XrResult XRAPI_CALL layer_xrGetActionStateBoolean(
    XrSession session, const XrActionStateGetInfo *getInfo,
    XrActionStateBoolean *state)
{
    if (g_next_get_bool == NULL) {
        return XR_ERROR_FUNCTION_UNSUPPORTED;
    }

    XrResult result = g_next_get_bool(session, getInfo, state);
    if (XR_FAILED(result)) {
        return result;
    }

    pthread_mutex_lock(&g_lock);
    ActionInfo *a = find_action_locked(getInfo->action);
    if (a != NULL && a->type == XR_ACTION_TYPE_BOOLEAN_INPUT) {
        InjectSlot *s = select_slot_locked(a, getInfo->subactionPath);
        if (s != NULL && s->set) {
            state->isActive = XR_TRUE;
            state->currentState = s->bool_value ? XR_TRUE : XR_FALSE;
            state->changedSinceLastSync =
                s->changed_this_sync ? XR_TRUE : XR_FALSE;
            state->lastChangeTime = s->last_change_time;
            LOG_DEBUG("GET %s state=%d changed=%d path=%s",
                      a->name, (int)state->currentState,
                      (int)state->changedSinceLastSync, s->path_str);
            s->changed_this_sync = false;
        }
    }
    pthread_mutex_unlock(&g_lock);

    return result;
}

static XrResult XRAPI_CALL layer_xrGetActionStateFloat(
    XrSession session, const XrActionStateGetInfo *getInfo,
    XrActionStateFloat *state)
{
    if (g_next_get_float == NULL) {
        return XR_ERROR_FUNCTION_UNSUPPORTED;
    }

    XrResult result = g_next_get_float(session, getInfo, state);
    if (XR_FAILED(result)) {
        return result;
    }

    pthread_mutex_lock(&g_lock);
    ActionInfo *a = find_action_locked(getInfo->action);
    if (a != NULL && a->type == XR_ACTION_TYPE_FLOAT_INPUT) {
        InjectSlot *s = select_slot_locked(a, getInfo->subactionPath);
        if (s != NULL && s->set) {
            state->isActive = XR_TRUE;
            state->currentState = s->float_value;
            state->changedSinceLastSync =
                s->changed_this_sync ? XR_TRUE : XR_FALSE;
            state->lastChangeTime = s->last_change_time;
            s->changed_this_sync = false;
        }
    }
    pthread_mutex_unlock(&g_lock);

    return result;
}

static XrResult XRAPI_CALL layer_xrGetActionStateVector2f(
    XrSession session, const XrActionStateGetInfo *getInfo,
    XrActionStateVector2f *state)
{
    if (g_next_get_vec2 == NULL) {
        return XR_ERROR_FUNCTION_UNSUPPORTED;
    }

    XrResult result = g_next_get_vec2(session, getInfo, state);
    if (XR_FAILED(result)) {
        return result;
    }

    pthread_mutex_lock(&g_lock);
    ActionInfo *a = find_action_locked(getInfo->action);
    if (a != NULL && a->type == XR_ACTION_TYPE_VECTOR2F_INPUT) {
        InjectSlot *s = select_slot_locked(a, getInfo->subactionPath);
        if (s != NULL && s->set) {
            state->isActive = XR_TRUE;
            state->currentState = s->vec2_value;
            state->changedSinceLastSync =
                s->changed_this_sync ? XR_TRUE : XR_FALSE;
            state->lastChangeTime = s->last_change_time;
            s->changed_this_sync = false;
        }
    }
    pthread_mutex_unlock(&g_lock);

    return result;
}

static XrResult XRAPI_CALL layer_xrDestroyInstance(XrInstance instance)
{
    ipc_stop();

    XrResult result = XR_SUCCESS;
    if (g_next_destroy_instance != NULL) {
        result = g_next_destroy_instance(instance);
    }

    pthread_mutex_lock(&g_lock);
    free(g_actions);
    g_actions = NULL;
    g_action_count = g_action_cap = 0;
    free(g_sets);
    g_sets = NULL;
    g_set_count = g_set_cap = 0;
    pthread_mutex_unlock(&g_lock);

    g_instance = XR_NULL_HANDLE;
    return result;
}

static XrResult XRAPI_CALL layer_xrGetInstanceProcAddr(
    XrInstance instance, const char *name, PFN_xrVoidFunction *function)
{
    if (name == NULL || function == NULL) {
        return XR_ERROR_VALIDATION_FAILURE;
    }

    *function = NULL;

    if (strcmp(name, "xrGetInstanceProcAddr") == 0) {
        *function = (PFN_xrVoidFunction)layer_xrGetInstanceProcAddr;
        return XR_SUCCESS;
    }
    if (strcmp(name, "xrCreateInstance") == 0) {
        return g_next_gipa != NULL ? g_next_gipa(instance, name, function)
                                   : XR_ERROR_FUNCTION_UNSUPPORTED;
    }
    if (strcmp(name, "xrDestroyInstance") == 0) {
        *function = (PFN_xrVoidFunction)layer_xrDestroyInstance;
        return XR_SUCCESS;
    }
    if (strcmp(name, "xrCreateActionSet") == 0) {
        *function = (PFN_xrVoidFunction)layer_xrCreateActionSet;
        return XR_SUCCESS;
    }
    if (strcmp(name, "xrDestroyActionSet") == 0) {
        *function = (PFN_xrVoidFunction)layer_xrDestroyActionSet;
        return XR_SUCCESS;
    }
    if (strcmp(name, "xrCreateAction") == 0) {
        *function = (PFN_xrVoidFunction)layer_xrCreateAction;
        return XR_SUCCESS;
    }
    if (strcmp(name, "xrDestroyAction") == 0) {
        *function = (PFN_xrVoidFunction)layer_xrDestroyAction;
        return XR_SUCCESS;
    }
    if (strcmp(name, "xrSyncActions") == 0) {
        *function = (PFN_xrVoidFunction)layer_xrSyncActions;
        return XR_SUCCESS;
    }
    if (strcmp(name, "xrGetActionStateBoolean") == 0) {
        *function = (PFN_xrVoidFunction)layer_xrGetActionStateBoolean;
        return XR_SUCCESS;
    }
    if (strcmp(name, "xrGetActionStateFloat") == 0) {
        *function = (PFN_xrVoidFunction)layer_xrGetActionStateFloat;
        return XR_SUCCESS;
    }
    if (strcmp(name, "xrGetActionStateVector2f") == 0) {
        *function = (PFN_xrVoidFunction)layer_xrGetActionStateVector2f;
        return XR_SUCCESS;
    }

    return g_next_gipa != NULL ? g_next_gipa(instance, name, function)
                               : XR_ERROR_FUNCTION_UNSUPPORTED;
}

static void load_next_functions(XrInstance instance,
                                PFN_xrGetInstanceProcAddr gipa)
{
    if (gipa == NULL) {
        return;
    }

    gipa(instance, "xrCreateActionSet",
         (PFN_xrVoidFunction *)&g_next_create_action_set);
    gipa(instance, "xrDestroyActionSet",
         (PFN_xrVoidFunction *)&g_next_destroy_action_set);
    gipa(instance, "xrCreateAction",
         (PFN_xrVoidFunction *)&g_next_create_action);
    gipa(instance, "xrDestroyAction",
         (PFN_xrVoidFunction *)&g_next_destroy_action);
    gipa(instance, "xrSyncActions",
         (PFN_xrVoidFunction *)&g_next_sync_actions);
    gipa(instance, "xrGetActionStateBoolean",
         (PFN_xrVoidFunction *)&g_next_get_bool);
    gipa(instance, "xrGetActionStateFloat",
         (PFN_xrVoidFunction *)&g_next_get_float);
    gipa(instance, "xrGetActionStateVector2f",
         (PFN_xrVoidFunction *)&g_next_get_vec2);
    gipa(instance, "xrPathToString",
         (PFN_xrVoidFunction *)&g_next_path_to_string);
    gipa(instance, "xrDestroyInstance",
         (PFN_xrVoidFunction *)&g_next_destroy_instance);
}

static XrResult XRAPI_CALL layer_xrCreateApiLayerInstance(
    const XrInstanceCreateInfo *info, const XrApiLayerCreateInfo *layerInfo,
    XrInstance *instance)
{
    if (layerInfo == NULL || layerInfo->nextInfo == NULL ||
        instance == NULL) {
        return XR_ERROR_INITIALIZATION_FAILED;
    }

    XrApiLayerCreateInfo nextInfo = *layerInfo;
    nextInfo.nextInfo = layerInfo->nextInfo->next;

    XrInstance newInstance = *instance;
    XrResult result = layerInfo->nextInfo->nextCreateApiLayerInstance(
        info, &nextInfo, &newInstance);
    if (XR_FAILED(result)) {
        return result;
    }

    *instance = newInstance;
    g_instance = newInstance;
    g_next_gipa = layerInfo->nextInfo->nextGetInstanceProcAddr;

    if (info != NULL) {
        snprintf(g_app_name, sizeof(g_app_name), "%s",
                 info->applicationInfo.applicationName);
    }

    ssize_t n = readlink("/proc/self/exe", g_exe_path,
                         sizeof(g_exe_path) - 1);
    if (n > 0) {
        g_exe_path[n] = '\0';
    }

    load_next_functions(newInstance, g_next_gipa);
    LOG_DEBUG("initialized for app=%s exe=%s", g_app_name, g_exe_path);
    ipc_start();

    return XR_SUCCESS;
}

/* ------------------------------------------------------------------ */
/* Loader entry point                                                 */
/* ------------------------------------------------------------------ */

LAYER_EXPORT XrResult XRAPI_CALL xrNegotiateLoaderApiLayerInterface(
    const XrNegotiateLoaderInfo *loaderInfo, const char *apiLayerName,
    XrNegotiateApiLayerRequest *apiLayerRequest)
{
    if (loaderInfo == NULL || apiLayerRequest == NULL || apiLayerName == NULL) {
        return XR_ERROR_INITIALIZATION_FAILED;
    }

    if (loaderInfo->structType != XR_LOADER_INTERFACE_STRUCT_LOADER_INFO ||
        loaderInfo->structVersion != XR_LOADER_INFO_STRUCT_VERSION ||
        loaderInfo->structSize != sizeof(XrNegotiateLoaderInfo) ||
        apiLayerRequest->structType !=
            XR_LOADER_INTERFACE_STRUCT_API_LAYER_REQUEST ||
        apiLayerRequest->structVersion != XR_API_LAYER_INFO_STRUCT_VERSION ||
        apiLayerRequest->structSize != sizeof(XrNegotiateApiLayerRequest) ||
        loaderInfo->minInterfaceVersion > XR_CURRENT_LOADER_API_LAYER_VERSION ||
        loaderInfo->maxInterfaceVersion < XR_CURRENT_LOADER_API_LAYER_VERSION ||
        loaderInfo->maxApiVersion < XR_MAKE_VERSION(1, 0, 0) ||
        loaderInfo->minApiVersion > XR_CURRENT_API_VERSION ||
        strcmp(apiLayerName, LAYER_NAME) != 0) {
        return XR_ERROR_INITIALIZATION_FAILED;
    }

    apiLayerRequest->layerInterfaceVersion =
        XR_CURRENT_LOADER_API_LAYER_VERSION;
    /*
     * We only use OpenXR 1.0 core entry points.  Report the loader's maximum
     * supported version so this layer also works with the older loader that
     * xrizer links statically (currently 1.1.54, while our build headers may
     * be newer).
     */
    apiLayerRequest->layerApiVersion =
        (loaderInfo->maxApiVersion < XR_CURRENT_API_VERSION)
            ? loaderInfo->maxApiVersion
            : XR_CURRENT_API_VERSION;
    apiLayerRequest->getInstanceProcAddr = layer_xrGetInstanceProcAddr;
    apiLayerRequest->createApiLayerInstance = layer_xrCreateApiLayerInstance;

    return XR_SUCCESS;
}
