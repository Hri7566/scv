#include <malloc.h>
#include <stdint.h>
#include <libdragon.h>

#include "interrupt.h"
#include "usb.h"

void rle_decode(uint8_t *src, uint16_t *dst) {
    int pixels_written = 0;
    const int total_pixels = 320 * 240;

    while (pixels_written < total_pixels) {
        uint16_t color = ((uint16_t)src[0] << 8) | src[1] << 1;
        uint8_t count = src[2];
        src += 3;
        for (int i = 0; i < count; i++) {
            *dst++ = color;
        }
        pixels_written += count;
    }
}

int main(void) {
    display_init(RESOLUTION_320x240, DEPTH_16_BPP, 3, GAMMA_NONE, FILTERS_DISABLED);
    usb_initialize();

    // align the buffer to 16 bytes
    static uint8_t compressed[((320 * 240 * 3) + 15) & ~15] __attribute__((aligned(16)));

    while (1) {
        unsigned long header = usb_poll();
        if (header != 0) {
            int datatype = USBHEADER_GETTYPE(header);
            int size     = USBHEADER_GETSIZE(header);
            if (datatype == DATATYPE_RAWBINARY) {
                usb_read(compressed, size);
                surface_t *disp = display_get();
                uint16_t *dst = (uint16_t*)disp->buffer;
                rle_decode(compressed, dst);
                data_cache_hit_writeback(dst, 320 * 240 * 2);
                display_show(disp);
            } else {
                usb_purge();
            }
        }
    }
}
