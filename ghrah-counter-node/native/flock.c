#include <errno.h>
#include <node_api.h>
#include <string.h>
#include <sys/file.h>

static napi_value acquire(napi_env env, napi_callback_info info) {
    size_t argc = 1;
    napi_value argument;
    int32_t fd;
    if (napi_get_cb_info(env, info, &argc, &argument, NULL, NULL) != napi_ok ||
        argc != 1 || napi_get_value_int32(env, argument, &fd) != napi_ok || fd < 0) {
        napi_throw_type_error(env, NULL, "Expected a file descriptor");
        return NULL;
    }

    int result;
    do {
        result = flock(fd, LOCK_EX | LOCK_NB);
    } while (result < 0 && errno == EINTR);
    if (result < 0) {
        int error = errno;
        const char *code = error == EWOULDBLOCK || error == EAGAIN
            ? "COUNTER_LOCKED" : "COUNTER_LOCK_FAILED";
        napi_throw_error(env, code, strerror(error));
        return NULL;
    }

    napi_value value;
    napi_get_undefined(env, &value);
    return value;
}

NAPI_MODULE_INIT() {
    napi_value function;
    napi_create_function(env, "acquire", NAPI_AUTO_LENGTH, acquire, NULL, &function);
    napi_set_named_property(env, exports, "acquire", function);
    return exports;
}
