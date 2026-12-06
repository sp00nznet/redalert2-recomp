#ifndef RA2_RECORD_PIPE_H
#define RA2_RECORD_PIPE_H

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

/* Pass recording filenames as argv, never as shell commands. */
static FILE *record_pipe_open(char *const argv[], pid_t *child) {
    int descriptors[2], error;
    posix_spawn_file_actions_t actions;
    if (pipe(descriptors) != 0) return NULL;
    if (fcntl(descriptors[0], F_SETFD, FD_CLOEXEC) == -1 ||
        fcntl(descriptors[1], F_SETFD, FD_CLOEXEC) == -1) {
        error = errno;
        close(descriptors[0]); close(descriptors[1]); errno = error;
        return NULL;
    }
    error = posix_spawn_file_actions_init(&actions);
    if (!error) {
        error = posix_spawn_file_actions_adddup2(&actions, descriptors[0], STDIN_FILENO);
        if (!error && descriptors[0] != STDIN_FILENO)
            error = posix_spawn_file_actions_addclose(&actions, descriptors[0]);
        if (!error) error = posix_spawn_file_actions_addclose(&actions, descriptors[1]);
        if (!error) error = posix_spawnp(child, argv[0], &actions, NULL, argv, environ);
        posix_spawn_file_actions_destroy(&actions);
    }
    close(descriptors[0]);
    if (error) {
        close(descriptors[1]); errno = error;
        return NULL;
    }
    FILE *stream = fdopen(descriptors[1], "w");
    if (!stream) {
        error = errno;
        close(descriptors[1]);
        kill(*child, SIGTERM);
        while (waitpid(*child, NULL, 0) == -1 && errno == EINTR) {}
        errno = error;
    }
    return stream;
}

static int record_pipe_close(FILE *stream, pid_t child) {
    int status;
    int closed = fclose(stream);
    pid_t result;
    do { result = waitpid(child, &status, 0); } while (result == -1 && errno == EINTR);
    return closed == EOF || result == -1 ? -1 : status;
}

#endif
