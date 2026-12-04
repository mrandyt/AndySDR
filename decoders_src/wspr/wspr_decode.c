/* AndySDR WSPR decoder front end (GPL-3.0-or-later).
 *
 * Decodes one 2-minute WSPR slot with the C WSPR decoder from Guenael's rtlsdr-wsprd (GPL-3.0, itself derived from
 * K1JT/K9AN's wsprd in WSJT-X).  The build fetches that decoder (its wsprd/ folder) at a pinned commit.
 * Input: raw float32 I/Q, interleaved, 375 samples/s, centred 1500 Hz above the dial frequency.
 *
 *   wspr_decode <file.iq> <dial_hz>   one line per decode:  WSPR <MHz> <snr> <dt> <drift> <call> <loc> <dBm>
 *   wspr_decode --selftest            makes a "K1JT FN20QI 20" signal in noise and decodes it (exit 0 if found)
 */
#include <stdint.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "wsprd/wsprd.h"
#include "wsprd/wsprsim_utils.h"

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif
#define RATE 375
#define SECS 120
#define N (RATE * SECS)

static float I[N], Q[N];

static int run(int n, int dial) {
    struct decoder_options o;
    memset(&o, 0, sizeof o);
    o.freq = dial;
    o.quickmode = 0;
    o.usehashtable = 1;
    o.npasses = 2;
    o.subtraction = 1;
    static struct decoder_results res[100];
    int nr = 0;
    wspr_decode(I, Q, n, o, res, &nr);
    for (int i = 0; i < nr; i++)
        printf("WSPR %.6f %.1f %.2f %d %s %s %s\n", res[i].freq, res[i].snr, res[i].dt, (int)lrintf(res[i].drift),
               res[i].call[0] ? res[i].call : "?", res[i].loc[0] ? res[i].loc : "-", res[i].pwr[0] ? res[i].pwr : "-");
    fflush(stdout);
    return nr;
}

static float gauss(void) {
    float u1 = (rand() + 1.0f) / (RAND_MAX + 2.0f), u2 = (rand() + 1.0f) / (RAND_MAX + 2.0f);
    return sqrtf(-2.0f * logf(u1)) * cosf(6.2831853f * u2);
}

int main(int argc, char **argv) {
    if (argc >= 2 && strcmp(argv[1], "--selftest") == 0) {
        unsigned char sym[162];
        char msg[] = "K1JT FN20QI 20";
        static char hashtab[HASHTAB_SIZE * HASHTAB_ENTRY_LEN], loctab[HASHTAB_SIZE * LOCTAB_ENTRY_LEN];
        get_wspr_channel_symbols(msg, hashtab, loctab, sym);
        double phi = 0, df = 375.0 / 256.0, dt = 1.0 / 375.0;
        for (int i = 0; i < N; i++) { I[i] = 0.02f * gauss(); Q[i] = 0.02f * gauss(); }
        for (int i = 0; i < 162; i++) {
            double dphi = 2 * M_PI * dt * (50.0 + (sym[i] - 1.5) * df);
            for (int j = 0; j < 256; j++) {
                int k = (int)(2.0 / dt) + 256 * i + j;
                I[k] += (float)cos(phi); Q[k] += (float)sin(phi); phi += dphi;
            }
        }
        return run(N, 14095600) > 0 ? 0 : 1;
    }
    if (argc < 3) { fprintf(stderr, "usage: wspr_decode file.iq dial_hz | --selftest\n"); return 2; }
    FILE *f = fopen(argv[1], "rb");
    if (!f) { fprintf(stderr, "cannot open %s\n", argv[1]); return 2; }
    static float buf[2 * N];
    int n = (int)fread(buf, sizeof(float), 2 * N, f) / 2;
    fclose(f);
    float mx = 1e-24f;
    for (int i = 0; i < n; i++) {
        I[i] = buf[2 * i]; Q[i] = -buf[2 * i + 1];          /* the decoder's sign convention (as wsprsim) */
        if (fabsf(I[i]) > mx) mx = fabsf(I[i]);
        if (fabsf(Q[i]) > mx) mx = fabsf(Q[i]);
    }
    for (int i = 0; i < n; i++) { I[i] *= 0.5f / mx; Q[i] *= 0.5f / mx; }
    run(n, atoi(argv[2]));
    return 0;
}
