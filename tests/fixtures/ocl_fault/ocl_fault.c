/*
 * ocl_fault: preload library that makes one OpenCL buffer creation fail.
 *
 * VMAFX_OCL_FAULT=N fails the Nth call of clCreateBuffer in the process with
 * CL_MEM_OBJECT_ALLOCATION_FAILURE and writes "ocl_fault: injected
 * clCreateBuffer failure (call N)" to stderr. Every other call reaches the
 * OpenCL loader. tests/test_tonemap_opencl.py builds and preloads this file.
 * The types follow the OpenCL API (cl_mem_flags is 64 bits wide, cl_int 32),
 * so the build needs no OpenCL headers.
 *
 * SPDX-FileCopyrightText: 2026 Lusoris
 * SPDX-License-Identifier: EUPL-1.2
 */

#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

enum { MEM_OBJECT_ALLOCATION_FAILURE = -4, DECIMAL_BASE = 10 };

typedef void *(*create_buffer)(void *, uint64_t, size_t, void *, int32_t *);

void *clCreateBuffer(void *context, uint64_t flags, size_t size, void *host, int32_t *err);

void *clCreateBuffer(void *context, uint64_t flags, size_t size, void *host, int32_t *err)
{
    static long calls;
    const char *fault = getenv("VMAFX_OCL_FAULT");
    union {
        void *symbol;
        create_buffer function;
    } next = {dlsym(RTLD_NEXT, "clCreateBuffer")};

    calls++;
    if (!next.symbol || (fault && strtol(fault, NULL, DECIMAL_BASE) == calls)) {
        (void)dprintf(STDERR_FILENO, "ocl_fault: %s clCreateBuffer failure (call %ld)\n",
                      next.symbol ? "injected" : "no next", calls);
        if (err) {
            *err = MEM_OBJECT_ALLOCATION_FAILURE;
        }
        return NULL;
    }
    return next.function(context, flags, size, host, err);
}
