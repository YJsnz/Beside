// Incremental driver for the pinned Rockchip Zipformer example.
// Include the upstream implementation to reuse its RKNN cache and greedy
// decoder helpers. Build against the exact revision documented in README.md.
#include "rknpu2/zipformer.cc"

#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <memory>
#include <sstream>
#include <unistd.h>

static FILE *wire;

static void reply(const std::string &line)
{
    fprintf(wire, "%s\n", line.c_str());
    fflush(wire);
}

static std::string hex_text(const std::vector<std::string> &tokens)
{
    static const char digits[] = "0123456789abcdef";
    std::string result;
    for (const auto &token : tokens) {
        for (unsigned char c : token) {
            result += digits[c >> 4];
            result += digits[c & 15];
        }
    }
    return result;
}

static void clear_buffers(rknn_app_context_t &context)
{
    for (int i = 0; i < context.io_num.n_input; ++i)
        if (context.inputs[i].buf) memset(context.inputs[i].buf, 0, context.inputs[i].size);
    for (int i = 0; i < context.io_num.n_output; ++i)
        if (context.outputs[i].buf) memset(context.outputs[i].buf, 0, context.outputs[i].size);
}

class Utterance {
    rknn_zipformer_context_t &ctx;
    VocabEntry *vocab;
    std::unique_ptr<knf::OnlineFbank> fbank;
    std::vector<std::string> tokens;
    std::vector<float> timestamps;
    int position = 0;
    int frame_offset = 0;
    int samples = 0;

    int decode_window()
    {
        auto &encoder = ctx.encoder_context;
        if (get_kbank_frames(fbank.get(), position, N_SEGMENT, (float *)encoder.inputs[0].buf) < 0)
            return -1;
        int ret = greedy_search(&ctx, (float *)encoder.inputs[0].buf,
            (float *)encoder.outputs[0].buf, (float *)ctx.decoder_context.outputs[0].buf,
            (int64_t *)ctx.decoder_context.inputs[0].buf,
            (float *)ctx.joiner_context.outputs[0].buf, vocab, tokens, timestamps,
            position, frame_offset);
        if (ret < 0) return ret;
        position += N_OFFSET;
        fbank->Pop(N_OFFSET);
        return 0;
    }

public:
    Utterance(rknn_zipformer_context_t &context, VocabEntry *words) : ctx(context), vocab(words)
    {
        clear_buffers(ctx.encoder_context);
        clear_buffers(ctx.decoder_context);
        clear_buffers(ctx.joiner_context);
        knf::FbankOptions options;
        options.frame_opts.samp_freq = SAMPLE_RATE;
        options.mel_opts.num_bins = N_MELS;
        options.mel_opts.high_freq = -400;
        options.frame_opts.dither = 0;
        options.frame_opts.snip_edges = false;
        fbank.reset(new knf::OnlineFbank(options));
    }

    bool accept(const std::vector<unsigned char> &pcm)
    {
        int count = pcm.size() / 2;
        if (samples + count > SAMPLE_RATE * 30) return false;
        samples += count;
        std::vector<float> wave(count);
        for (int i = 0; i < count; ++i) {
            uint16_t raw = (uint16_t)pcm[2*i] | ((uint16_t)pcm[2*i+1] << 8);
            int value = raw >= 32768 ? (int)raw - 65536 : (int)raw;
            wave[i] = value / 32768.0f;
        }
        fbank->AcceptWaveform(SAMPLE_RATE, wave.data(), count);
        while (fbank->NumFramesReady() - position >= N_SEGMENT)
            if (decode_window() < 0) return false;
        return true;
    }

    bool finish()
    {
        if (!samples) return true;
        // Match the upstream file demo's final padded window.
        int remaining = fbank->NumFramesReady() - position;
        if (remaining > 0 && remaining < N_SEGMENT) {
            std::vector<float> padding((N_SEGMENT - remaining) * 160 + 320, 0.0f);
            fbank->AcceptWaveform(SAMPLE_RATE, padding.data(), padding.size());
        }
        fbank->InputFinished();
        if (fbank->NumFramesReady() - position >= N_SEGMENT)
            return decode_window() >= 0;
        return true;
    }

    std::string text() const { return hex_text(tokens); }
};

int main(int argc, char **argv)
{
    if (argc != 4) return 2;
    wire = fdopen(dup(STDOUT_FILENO), "w");
    if (!wire || dup2(STDERR_FILENO, STDOUT_FILENO) < 0) return 2;
    rknn_zipformer_context_t ctx{};
    VocabEntry vocab[VOCAB_NUM]{};
    if (read_vocab(VOCAB_PATH, vocab) != 0) { reply("ERROR"); return 1; }
    rknn_app_context_t *models[] = {&ctx.encoder_context, &ctx.decoder_context, &ctx.joiner_context};
    for (int i = 0; i < 3; ++i) {
        if (init_zipformer_model(argv[i+1], models[i]) != 0) { reply("ERROR"); return 1; }
        build_input_output(models[i]);
    }
    reply("READY");
    std::unique_ptr<Utterance> active;
    std::string line;
    while (std::getline(std::cin, line)) {
        if (line == "START") {
            if (active) { reply("ERROR"); continue; }
            active.reset(new Utterance(ctx, vocab));
            reply("STARTED");
        } else if (line.rfind("A ", 0) == 0) {
            std::istringstream args(line.substr(2));
            int size = 0;
            char extra;
            if (!(args >> size) || (args >> extra) || size <= 0 || size > 32000 || size % 2) {
                reply("ERROR"); break;
            }
            std::vector<unsigned char> pcm(size);
            if (!std::cin.read((char *)pcm.data(), size)) { reply("ERROR"); break; }
            if (!active || !active->accept(pcm)) { active.reset(); reply("ERROR"); continue; }
            reply("PARTIAL " + active->text());
        } else if (line == "END") {
            if (!active || !active->finish()) { active.reset(); reply("ERROR"); continue; }
            reply("FINAL " + active->text());
            active.reset();
        } else if (line == "CANCEL") {
            active.reset();
            reply("CANCELLED");
        } else if (line == "QUIT") {
            reply("BYE"); break;
        } else {
            reply("ERROR");
        }
    }
    active.reset();
    for (auto *model : models) release_zipformer_model(model);
    for (auto &word : vocab) free(word.token);
    fclose(wire);
    return 0;
}
