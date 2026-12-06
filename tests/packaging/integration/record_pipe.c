#include "record_pipe.h"

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    pid_t child;
    char *args[] = {argv[1], "--owned-output", argv[2], NULL};
    FILE *stream = record_pipe_open(args, &child);
    if (!stream) return 1;
    fputs("owned recording probe", stream);
    int status = record_pipe_close(stream, child);
    return status != -1 && WIFEXITED(status) ? WEXITSTATUS(status) : 3;
}
