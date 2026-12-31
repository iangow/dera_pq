// Only the main thread touches R objects. The asynchronous task fills one
// reusable buffer and leaves any unread bytes in libarchive's current block.
#define R_NO_REMAP
#include <R.h>
#include <Rinternals.h>
#include <R_ext/Rdynload.h>
#include <R_ext/Visibility.h>

#ifdef HAVE_LIBARCHIVE
#include <archive.h>
#include <archive_entry.h>
#include <cstdio>
#include <cstring>
#include <future>
#include <memory>
#include <stdexcept>
#include <vector>

namespace {
class Reader {
    std::unique_ptr<archive, decltype(&archive_read_free)> input{
        archive_read_new(), archive_read_free};
    const size_t target;
    const unsigned char *data = nullptr;
    size_t left = 0;
    bool header = true;
    bool eof = false;
    std::vector<unsigned char> block;
    // Destroy first so an outstanding read finishes before we free its storage.
    std::future<void> pending;

    void check(int status) {
        if (status != ARCHIVE_OK) {
            const char *message = archive_error_string(input.get());
            throw std::runtime_error(message ? message : "ZIP read error");
        }
    }

    void read() {
        block.clear();
        while (!eof) {
            if (!left) {
                const void *bytes;
                la_int64_t offset;
                int status = archive_read_data_block(input.get(), &bytes, &left, &offset);
                if (status == ARCHIVE_EOF) {
                    eof = true;
                    break;
                }
                check(status);
                data = static_cast<const unsigned char *>(bytes);
                if (!left) continue;
            }
            // The header has already been read by .member_layout(). For each
            // subsequent block, finish the first line reaching the size limit.
            size_t skip = 0;
            if (!header && block.size() < target) skip = target - block.size() - 1;
            const void *end = skip < left
                ? std::memchr(data + skip, '\n', left - skip) : nullptr;
            size_t n = end ? static_cast<const unsigned char *>(end) - data + 1 : left;
            if (!header) block.insert(block.end(), data, data + n);
            data += n;
            left -= n;
            if (end) {
                if (!header) break;
                header = false;
            }
        }
    }

public:
    Reader(const char *path, const char *member, int size) : target(size) {
        if (!input) throw std::runtime_error("Cannot allocate ZIP reader");
        check(archive_read_support_format_zip_seekable(input.get()));
        check(archive_read_open_filename(input.get(), path, 131072));
        for (;;) {
            archive_entry *entry;
            int status = archive_read_next_header(input.get(), &entry);
            if (status == ARCHIVE_EOF) throw std::runtime_error("Missing ZIP member");
            check(status);
            const char *name = archive_entry_pathname(entry);
            if (name && std::strcmp(name, member) == 0) break;
            check(archive_read_data_skip(input.get()));
        }
        block.reserve(target + 65536);
        start();
    }

    void start() {
        if (!eof) pending = std::async(std::launch::async, &Reader::read, this);
    }

    SEXP next() {
        if (!pending.valid()) return Rf_allocVector(RAWSXP, 0);
        pending.get();  // Also propagates decompression and CRC failures.
        SEXP result = Rf_allocVector(RAWSXP, block.size());
        if (!block.empty()) std::memcpy(RAW(result), block.data(), block.size());
        start();
        return result;
    }
};

void release(SEXP ptr) {
    delete static_cast<Reader *>(R_ExternalPtrAddr(ptr));
    R_ClearExternalPtr(ptr);
}

// Leave the catch block before R transfers control back to its error handler.
template <typename F> SEXP checked(F action) {
    char message[512];
    try {
        return action();
    } catch (const std::exception &e) {
        std::snprintf(message, sizeof(message), "%s", e.what());
    } catch (...) {
        std::snprintf(message, sizeof(message), "Unknown ZIP reader error");
    }
    Rf_error("ZIP read-ahead failed: %s", message);
}

SEXP tag() { return Rf_install("dera.pq.zip"); }

Reader *reader(SEXP ptr) {
    if (TYPEOF(ptr) != EXTPTRSXP || R_ExternalPtrTag(ptr) != tag())
        Rf_error("Invalid ZIP reader");
    return static_cast<Reader *>(R_ExternalPtrAddr(ptr));
}

SEXP zip_open(SEXP file, SEXP member, SEXP size) {
    if (!Rf_isString(file) || XLENGTH(file) != 1 || STRING_ELT(file, 0) == NA_STRING ||
        !Rf_isString(member) || XLENGTH(member) != 1 || STRING_ELT(member, 0) == NA_STRING)
        Rf_error("Invalid ZIP path or member");
    int n = Rf_asInteger(size);
    if (n <= 0) Rf_error("Invalid ZIP block size");
    SEXP ptr = PROTECT(R_MakeExternalPtr(nullptr, tag(), R_NilValue));
    R_RegisterCFinalizerEx(ptr, release, TRUE);
    const char *path = Rf_translateChar(STRING_ELT(file, 0));
    const char *name = Rf_translateChar(STRING_ELT(member, 0));
    checked([&]() {
        R_SetExternalPtrAddr(ptr, new Reader(path, name, n));
        return ptr;
    });
    UNPROTECT(1);
    return ptr;
}

SEXP zip_next(SEXP ptr) {
    Reader *r = reader(ptr);
    if (!r) Rf_error("ZIP reader is closed");
    return checked([&]() { return r->next(); });
}

SEXP zip_close(SEXP ptr) {
    if (reader(ptr)) release(ptr);
    return R_NilValue;
}
SEXP zip_available() { return Rf_ScalarLogical(TRUE); }
} // namespace
#else
// Keep the same registered interface in installations without libarchive.
namespace {
SEXP zip_available() { return Rf_ScalarLogical(FALSE); }
SEXP zip_open(SEXP, SEXP, SEXP) { Rf_error("Built without libarchive"); }
SEXP zip_next(SEXP) { Rf_error("Built without libarchive"); }
SEXP zip_close(SEXP) { Rf_error("Built without libarchive"); }
} // namespace
#endif

extern "C" void attribute_visible R_init_dera_pq(DllInfo *dll) {
    static const R_CallMethodDef methods[] = {
        {"zip_available", reinterpret_cast<DL_FUNC>(&zip_available), 0},
        {"zip_open", reinterpret_cast<DL_FUNC>(&zip_open), 3},
        {"zip_next", reinterpret_cast<DL_FUNC>(&zip_next), 1},
        {"zip_close", reinterpret_cast<DL_FUNC>(&zip_close), 1},
        {nullptr, nullptr, 0}
    };
    R_registerRoutines(dll, nullptr, methods, nullptr, nullptr);
    R_useDynamicSymbols(dll, FALSE);
    R_forceSymbols(dll, TRUE);
}
