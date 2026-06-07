all: scv.z64
.PHONY: all

BUILD_DIR = build
include $(N64_INST)/include/n64.mk

OBJS = $(BUILD_DIR)/scv.o $(BUILD_DIR)/usb.o

scv.z64: N64_ROM_TITLE = "SCV PLAYER"

$(BUILD_DIR)/scv.elf: $(OBJS)

clean:
	rm -rf $(BUILD_DIR) *.z64
.PHONY: clean

-include $(wildcard $(BUILD_DIR)/*.d)
