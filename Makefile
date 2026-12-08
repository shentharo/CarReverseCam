CC ?= gcc
CFLAGS ?= -O2 -Wall -Wextra

.PHONY: all clean install uninstall

all: carcam

carcam: carcam.c
	$(CC) $(CFLAGS) -o $@ $<

install: carcam
	install -m 0755 carcam /usr/local/bin/carcam
	install -m 0644 carcam.service /etc/systemd/system/carcam.service
	systemctl daemon-reload
	@echo "Installed /usr/local/bin/carcam and carcam.service."
	@echo "Enable on boot with: sudo systemctl enable --now carcam"

uninstall:
	-systemctl disable --now carcam 2>/dev/null || true
	rm -f /usr/local/bin/carcam /etc/systemd/system/carcam.service
	systemctl daemon-reload

clean:
	rm -f carcam
