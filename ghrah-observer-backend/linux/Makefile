# SPDX-License-Identifier: Apache-2.0
CFLAGS ?= -O2 -Wall -Wextra
LDLIBS = -lX11 -lXtst -lXcomposite -lturbojpeg

../build/observer-x11: bridge.c
	mkdir -p $(@D)
	$(CC) $(CFLAGS) $< -o $@ $(LDLIBS)
