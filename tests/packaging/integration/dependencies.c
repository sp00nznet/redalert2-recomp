#include <SDL.h>
#include <SDL_ttf.h>
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/avutil.h>
#include <libswresample/swresample.h>
#include <stdio.h>

int main(int argc, char **argv) {
    const char *font_path = argc > 1 ? argv[1] : "/System/Library/Fonts/Supplemental/Arial.ttf";
    const enum AVCodecID codecs[] = {
        AV_CODEC_ID_BINKVIDEO, AV_CODEC_ID_BINKAUDIO_DCT,
        AV_CODEC_ID_BINKAUDIO_RDFT, AV_CODEC_ID_MP3
    };
    for (unsigned i = 0; i < sizeof(codecs) / sizeof(codecs[0]); ++i) {
        if (!avcodec_find_decoder(codecs[i])) return 2;
    }
    if (!av_find_input_format("bink") || !av_find_input_format("mp3")) return 3;
    AVCodecParserContext *parser = av_parser_init(AV_CODEC_ID_MP3);
    if (!parser) return 4;
    av_parser_close(parser);
    SwrContext *resampler = swr_alloc();
    if (!resampler) return 5;
    swr_free(&resampler);
    printf("avformat=%u avcodec=%u avutil=%u swresample=%u\n",
           avformat_version(), avcodec_version(), avutil_version(), swresample_version());
    if (SDL_Init(SDL_INIT_VIDEO | SDL_INIT_AUDIO) || TTF_Init()) return 6;
    SDL_Window *window = SDL_CreateWindow("Owned dependency probe", SDL_WINDOWPOS_CENTERED,
                                         SDL_WINDOWPOS_CENTERED, 640, 480, 0);
    if (!window) return 7;
    TTF_Font *font = TTF_OpenFont(font_path, 24);
    if (!font) return 8;
    SDL_Surface *text = TTF_RenderUTF8_Blended(font, "SDL and FreeType", (SDL_Color){255,255,255,255});
    if (!text) return 9;
    SDL_Surface *surface = SDL_GetWindowSurface(window);
    if (!surface || SDL_BlitSurface(text, NULL, surface, NULL) || SDL_UpdateWindowSurface(window)) return 10;
    SDL_Delay(1000);
    SDL_FreeSurface(text);
    TTF_CloseFont(font);
    SDL_DestroyWindow(window);
    TTF_Quit();
    SDL_Quit();
    return 0;
}
