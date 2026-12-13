"use client";

import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { BookOpen, Check, Headphones, Loader2, Search, SearchX, Upload, X } from "lucide-react";
import type { BookSummary, CatalogueHighlights, CatalogueResult } from "@aab/contracts";
import { api, messageOf } from "@/lib/api";
import { BookCard } from "./BookCard";
import { BookGrid } from "./BookGrid";
import { UploadForm } from "./UploadForm";

type Filter = "all" | "public" | "shelf" | "processing";

/** Per-source import lifecycle: in flight, done, failed, or still preparing. */
type ImportState = "busy" | "added" | "failed" | "pending";

type Props = {
  books: BookSummary[];
  loading: boolean;
  libraryIds: Set<string>;
  playingBookId: string | null;
  onOpen: (id: string) => void;
  onPlay: (id: string) => void;
  onHide: (id: string) => void;
  onUploaded: (id: string) => void;
  onImported: () => void;
};

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "public", label: "Public domain" },
  { id: "shelf", label: "On your shelf" },
  { id: "processing", label: "Preparing" },
];

function matchesFilter(book: BookSummary, filter: Filter, libraryIds: Set<string>): boolean {
  switch (filter) {
    case "public":
      return book.rights_basis.startsWith("public_domain");
    case "shelf":
      return libraryIds.has(book.id);
    case "processing":
      return book.status !== "ready";
    default:
      return true;
  }
}

/** The catalogue home: search, filters, a continue rail and the full cover grid. */
export function BrowseView({
  books,
  loading,
  libraryIds,
  playingBookId,
  onOpen,
  onPlay,
  onHide,
  onUploaded,
  onImported,
}: Props) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [sourceResults, setSourceResults] = useState<CatalogueResult[]>([]);
  const [sourceTerm, setSourceTerm] = useState("");
  const [sourceBusy, setSourceBusy] = useState(false);
  const [sourceError, setSourceError] = useState("");
  const [importStates, setImportStates] = useState<Record<string, ImportState>>({});
  const [importProgress, setImportProgress] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState("");
  const [highlights, setHighlights] = useState<CatalogueHighlights | null>(null);
  const [uploadOpen, setUploadOpen] = useState(false);
  // Monotonic id so a slow internet response for an older term cannot overwrite the
  // results of the term currently typed.
  const searchSeq = useRef(0);
  const deferredQuery = useDeferredValue(query.trim().toLowerCase());

  useEffect(() => {
    let cancelled = false;
    // Discovery is best effort and never blocks the catalogue: a rail simply
    // stays empty if the server cannot reach its source.
    void api
      .catalogueHighlights()
      .then((next) => {
        if (!cancelled) setHighlights(next);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  // One search for both catalogues: the local library filters on every keystroke and
  // the same term goes to the internet sources after a short pause. Results are shown
  // library-first.
  const runSourceSearch = useCallback(async (term: string) => {
    const seq = ++searchSeq.current;
    setSourceTerm(term.toLowerCase());
    setSourceBusy(true);
    setSourceError("");
    try {
      const page = await api.catalogueSearch(term);
      if (seq !== searchSeq.current) return;
      setSourceResults(page.results);
    } catch (err) {
      if (seq !== searchSeq.current) return;
      setSourceError(messageOf(err));
      setSourceResults([]);
    } finally {
      if (seq === searchSeq.current) setSourceBusy(false);
    }
  }, []);

  // Debounce the internet lookup: typing must not fire one external request per key.
  useEffect(() => {
    const term = query.trim();
    if (!term || term.toLowerCase() === sourceTerm) return;
    const timer = window.setTimeout(() => void runSourceSearch(term), 450);
    return () => window.clearTimeout(timer);
  }, [query, sourceTerm, runSourceSearch]);

  const clearQuery = () => {
    searchSeq.current += 1;
    setQuery("");
    setSourceResults([]);
    setSourceTerm("");
    setSourceBusy(false);
    setSourceError("");
  };

  const resetSearch = () => {
    clearQuery();
    setFilter("all");
    setNotice("");
  };

  const markImport = (key: string, state: ImportState) => {
    setImportStates((current) => ({ ...current, [key]: state }));
  };

  const clearImportProgress = (key: string) => {
    setImportProgress((current) => {
      const next = { ...current };
      delete next[key];
      return next;
    });
  };

  // The import endpoint only queues work; the worker creates the book a few
  // seconds later. Follow the job so the row shows progress and the outcome.
  const followImport = async (jobId: string, key: string, title: string) => {
    let state = "queued";
    let jobError = "";
    for (let attempt = 0; attempt < 30; attempt += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 2000));
      try {
        const job = await api.job(jobId);
        state = job.state;
        const message = job.error?.message;
        jobError = typeof message === "string" ? message : "";
        if (job.total > 0) {
          setImportProgress((current) => ({
            ...current,
            [key]: `${job.progress}/${job.total}`,
          }));
        }
      } catch {
        continue; // transient failure: keep waiting until the cap
      }
      if (state !== "queued" && state !== "running") break;
    }
    clearImportProgress(key);
    if (state === "succeeded") {
      markImport(key, "added");
      setNotice(`“${title}” is in your library.`);
      onImported();
      return;
    }
    if (state === "queued" || state === "running") {
      // Still working after the cap: keep the row disabled and say so instead of
      // pretending the book is ready (or that it failed).
      markImport(key, "pending");
      onImported();
      setSourceError(
        "Still preparing this book. It will appear in your library when ready.");
      return;
    }
    markImport(key, "failed");
    setSourceError(jobError || "This edition could not be imported. Try another source.");
  };

  const importSource = async (result: CatalogueResult) => {
    const key = `${result.source}:${result.identifier}`;
    markImport(key, "busy");
    setSourceError("");
    try {
      const queued = await api.importCatalogue(result.source, result.identifier, {
        title: result.title,
        author: result.author,
        language: result.language,
      });
      if (queued.restored || !queued.job_id) {
        // The existing copy is back on the shelf; there is no job to wait for.
        markImport(key, "added");
        setNotice(`“${result.title}” is in your library.`);
        onImported();
      } else {
        void followImport(queued.job_id, key, result.title);
      }
    } catch (err) {
      // Do not leave an Import button that can only fail again this session.
      markImport(key, "failed");
      setSourceError(messageOf(err));
    }
  };

  const filtered = useMemo(
    () =>
      books.filter((book) => {
        if (!matchesFilter(book, filter, libraryIds)) return false;
        if (!deferredQuery) return true;
        // Match what a listener searches for: the book's title or author.
        const haystack = `${book.title} ${book.author ?? ""}`.toLowerCase();
        return haystack.includes(deferredQuery);
      }),
    [books, deferredQuery, filter, libraryIds],
  );

  // Only show internet results for the term they were fetched for: typing a new term
  // must not leave the old list under the new heading.
  const sourcesForQuery = deferredQuery.length > 0 && sourceTerm === deferredQuery;

  const uploads = useMemo(() => books.filter((book) => book.mine).slice(0, 8), [books]);

  const totalWords = useMemo(
    () => books.reduce((sum, book) => sum + (book.word_count || 0), 0),
    [books],
  );

  return (
    <div className="space-y-8">
      <header className="space-y-4">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold uppercase tracking-[0.2em] text-mist-400">
              {books.length > 0
                ? `${books.length} ${books.length === 1 ? "title" : "titles"}${
                    totalWords >= 1000 ? ` · ${Math.round(totalWords / 1000)}k words` : ""
                  }`
                : "Your catalogue"}
            </p>
            <h1 className="mt-1 text-3xl font-black tracking-tight sm:text-4xl">Browse</h1>
            <p className="mt-1 max-w-xl text-sm text-mist-400">
              Public-domain books and your own uploads. Pick a title and we’ll prepare a
              full-cast audiobook you can play here.
            </p>
          </div>
          <div className="flex w-full items-center gap-2 sm:w-auto">
            <div className="relative min-w-0 flex-1 sm:w-80 sm:flex-none">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-mist-500" aria-hidden />
              <input
                className={`field !rounded-full !border-transparent !bg-ink-850 !py-2.5 !pl-9 ${
                  query ? "!pr-16" : "!pr-9"
                }`}
                placeholder="Search your library and the internet…"
                aria-label="Search your library and public book sources"
                value={query}
                onChange={(event) => {
                  setQuery(event.target.value);
                  if (!event.target.value.trim()) clearQuery();
                }}
              />
              {sourceBusy && (
                <Loader2
                  className={`absolute top-1/2 h-4 w-4 -translate-y-1/2 animate-spin text-mist-400 ${
                    query ? "right-9" : "right-3"
                  }`}
                  aria-hidden
                />
              )}
              {query && (
                <button
                  type="button"
                  onClick={clearQuery}
                  aria-label="Clear search"
                  className="absolute right-2 top-1/2 grid h-7 w-7 -translate-y-1/2 place-items-center rounded-full text-mist-400 transition-colors hover:bg-ink-800 hover:text-mist-100"
                >
                  <X className="h-4 w-4" aria-hidden />
                </button>
              )}
            </div>
            <button
              type="button"
              className="btn-ghost shrink-0 !px-3 sm:!px-4"
              onClick={() => setUploadOpen((open) => !open)}
              aria-expanded={uploadOpen}
              aria-label={uploadOpen ? "Hide the upload form" : "Add a book"}
            >
              <Upload className="h-4 w-4" aria-hidden />
              <span className="hidden sm:inline">{uploadOpen ? "Close" : "Add a book"}</span>
            </button>
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          {FILTERS.map((item) => {
            const active = filter === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setFilter(item.id)}
                aria-pressed={active}
                className={`rounded-full px-3.5 py-1.5 text-xs font-semibold transition-colors ${
                  active
                    ? "bg-mist-100 text-ink-950"
                    : "bg-ink-850 text-mist-300 hover:bg-ink-800 hover:text-mist-100"
                }`}
              >
                {item.label}
              </button>
            );
          })}
          {(query || filter !== "all") && (
            <button
              type="button"
              onClick={resetSearch}
              className="rounded-full px-3 py-1.5 text-xs font-semibold text-mist-400 hover:text-mist-100"
            >
              Reset
            </button>
          )}
        </div>
      </header>

      {notice && (
        <div
          role="status"
          aria-live="polite"
          className="flex flex-wrap items-center gap-2 rounded-xl border border-mint-400/30 bg-mint-400/10 px-4 py-2.5 text-sm text-mist-200"
        >
          <Check className="h-4 w-4 shrink-0 text-mint-400" aria-hidden />
          <span className="min-w-0 flex-1">{notice}</span>
          <button
            type="button"
            onClick={resetSearch}
            className="text-xs font-semibold text-mint-300 hover:text-mint-200"
          >
            Clear search
          </button>
          <button
            type="button"
            onClick={() => setNotice("")}
            aria-label="Dismiss"
            className="rounded-full p-1 text-mist-400 transition-colors hover:text-mist-100"
          >
            <X className="h-4 w-4" aria-hidden />
          </button>
        </div>
      )}

      {uploadOpen && (
        <section className="rounded-2xl bg-ink-900/60 p-4 sm:p-5">
          <div className="mb-4 flex items-center gap-2 text-sm font-bold text-mist-200">
            <Upload className="h-4 w-4 text-mint-400" aria-hidden />
            Add a book
            <span className="ml-1 hidden text-xs font-normal text-mist-500 sm:inline">
              TXT, Markdown, HTML, EPUB, DOCX or text-based PDF
            </span>
          </div>
          <div className="max-w-md">
            <UploadForm onUploaded={onUploaded} />
          </div>
        </section>
      )}

      {uploads.length > 0 && filter === "all" && !deferredQuery && (
        <section aria-labelledby="uploads-heading">
          <div className="mb-3 flex items-center gap-2">
            <Upload className="h-5 w-5 text-mint-400" aria-hidden />
            <h2 id="uploads-heading" className="text-xl font-bold">
              Your uploads
            </h2>
            <span className="badge">Only you can see these</span>
          </div>
          <div className="rail -mx-1 gap-3 px-1 pb-1">
            {uploads.map((book) => (
              <div key={book.id} className="w-40 shrink-0 sm:w-44">
                <BookCard
                  book={book}
                  playing={playingBookId === book.id}
                  inLibrary={libraryIds.has(book.id)}
                  onOpen={() => onOpen(book.id)}
                  onPlay={() => onPlay(book.id)}
                  onHide={() => onHide(book.id)}
                />
              </div>
            ))}
          </div>
        </section>
      )}

      {books.length === 0 && !loading ? (
        <section className="grid gap-6 rounded-2xl bg-gradient-to-br from-ink-850 to-ink-900 p-6 sm:p-10">
          <div>
            <span className="inline-grid h-14 w-14 place-items-center rounded-full bg-mint-400/15 text-mint-400">
              <Headphones className="h-7 w-7" aria-hidden />
            </span>
            <h2 className="mt-4 text-2xl font-black">Your catalogue is empty</h2>
            <p className="mt-2 max-w-md text-sm leading-relaxed text-mist-400">
              Upload an EPUB, DOCX, HTML, Markdown, TXT or text-based PDF with the
              <span className="font-semibold text-mist-200"> Add a book </span>
              button above, or search the public sources below. We’ll find the chapters,
              choose voices and prepare audio you can play here.
            </p>
          </div>
        </section>
      ) : filtered.length === 0 && !deferredQuery ? (
        <div className="flex flex-col items-center rounded-2xl border border-dashed border-ink-700 px-6 py-16 text-center">
          <SearchX className="h-8 w-8 text-mist-500" aria-hidden />
          <h2 className="mt-3 text-lg font-bold">No matches</h2>
          <p className="mt-1 max-w-sm text-sm text-mist-400">
            Nothing in the catalogue matches those filters. Try a different filter.
          </p>
          <button
            type="button"
            className="btn-ghost mt-4"
            onClick={resetSearch}
          >
            Clear filters
          </button>
        </div>
      ) : (
        <section aria-labelledby="catalogue-heading">
          <div className="mb-3 flex items-baseline justify-between gap-4">
            <h2 id="catalogue-heading" className="text-xl font-bold">
              {deferredQuery
                ? "Search results"
                : filter === "shelf" ? "On your shelf" : filter === "processing" ? "Preparing" : "All books"}
            </h2>
            <span className="text-xs text-mist-500">
              {filtered.length} in your library
              {sourcesForQuery && sourceResults.length > 0
                ? ` · ${sourceResults.length} from the internet`
                : ""}
            </span>
          </div>
          {filtered.length > 0 ? (
            <BookGrid
              books={filtered}
              loading={loading}
              playingBookId={playingBookId}
              libraryIds={libraryIds}
              onOpen={onOpen}
              onPlay={onPlay}
              onHide={onHide}
            />
          ) : (
            <p className="rounded-2xl border border-dashed border-ink-700 px-6 py-10 text-center text-sm text-mist-400">
              No books in your library match “{query.trim()}”. Searching the public
              sources…
            </p>
          )}

          {sourcesForQuery && (
            <div className="mt-6">
              <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.16em] text-mist-400">
                From the internet
                {sourceBusy && <Loader2 className="h-3 w-3 animate-spin" aria-hidden />}
              </div>
              {sourceError && <p className="mb-2 text-xs text-rose-400">{sourceError}</p>}
              {sourceResults.length > 0 && (
                <ul className="space-y-2">
                  {sourceResults.map((result) => (
                    <SourceResultRow
                      key={`${result.source}:${result.identifier}`}
                      result={result}
                      state={importStates[`${result.source}:${result.identifier}`]}
                      progress={importProgress[`${result.source}:${result.identifier}`]}
                      onImport={() => void importSource(result)}
                    />
                  ))}
                </ul>
              )}
              {!sourceBusy && !sourceError && sourceResults.length === 0 && (
                <p className="text-xs text-mist-500">No internet matches.</p>
              )}
            </div>
          )}
        </section>
      )}

      <section aria-labelledby="public-library-heading" className="space-y-4">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <div>
            <h2 id="public-library-heading" className="text-xl font-bold">
              Discover
            </h2>
            <p className="mt-1 text-sm text-mist-400">
              Public-domain books from Project Gutenberg, Open Library and the Internet
              Archive. Search above finds them together with your library; import one and
              it joins the catalogue.
            </p>
          </div>
        </div>

        <SourceRail title="Hot right now" results={highlights?.hot ?? []}
                    states={importStates} progress={importProgress} onImport={importSource} />
        <SourceRail title="Trending now" results={highlights?.trending ?? []}
                    states={importStates} progress={importProgress} onImport={importSource} />
        <SourceRail title="Latest public releases" results={highlights?.latest ?? []}
                    states={importStates} progress={importProgress} onImport={importSource} />
      </section>
    </div>
  );
}

/** One discovery rail of external catalogue results, each importable.
 *  Hidden entirely when its source answered nothing (offline or empty). */
function SourceRail({
  title,
  results,
  states,
  progress,
  onImport,
}: {
  title: string;
  results: CatalogueResult[];
  states: Record<string, ImportState>;
  progress: Record<string, string>;
  onImport: (result: CatalogueResult) => void;
}) {
  if (results.length === 0) return null;
  return (
    <div>
      <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.16em] text-mist-400">
        {title}
        <span className="badge">From the internet</span>
      </div>
      <ul className="grid gap-2 sm:grid-cols-2">
        {results.slice(0, 6).map((result) => (
          <SourceResultRow
            key={`${result.source}:${result.identifier}`}
            result={result}
            state={states[`${result.source}:${result.identifier}`]}
            progress={progress[`${result.source}:${result.identifier}`]}
            onImport={() => onImport(result)}
          />
        ))}
      </ul>
    </div>
  );
}

/** Compact source card: cover, provider badge, title, author and a one-line teaser. */
function SourceResultRow({
  result,
  state,
  progress,
  onImport,
}: {
  result: CatalogueResult;
  state?: ImportState;
  progress?: string;
  onImport: () => void;
}) {
  const [coverBroken, setCoverBroken] = useState(false);
  const busy = state === "busy" || state === "pending";
  const added = state === "added";
  const failed = state === "failed";
  return (
    <li className="flex items-center gap-3 rounded-lg bg-ink-950/50 p-3">
      {result.cover_url && !coverBroken ? (
        // Remote catalogue cover, loaded by the browser directly from the provider.
        <img
          src={result.cover_url}
          alt=""
          loading="lazy"
          onError={() => setCoverBroken(true)}
          className="h-16 w-11 shrink-0 rounded object-cover"
        />
      ) : (
        <div className="grid h-16 w-11 shrink-0 place-items-center rounded bg-ink-800 text-mist-500">
          <BookOpen className="h-5 w-5" aria-hidden />
        </div>
      )}
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="badge badge-gold">{result.source_name}</span>
          <span className="text-[11px] text-mist-500">
            {result.language.toUpperCase()}
          </span>
        </div>
        <p className="mt-0.5 truncate text-sm font-semibold text-mist-100">
          {result.title}
        </p>
        <p className="truncate text-xs text-mist-400">
          {result.author || "Unknown author"}
        </p>
        {result.description && (
          <p className="mt-0.5 line-clamp-2 text-[11px] leading-snug text-mist-500">
            {result.description}
          </p>
        )}
      </div>
      <button
        type="button"
        className="btn-ghost inline-flex min-w-28 items-center justify-center gap-1.5 whitespace-nowrap !px-3 !py-1.5 !text-xs"
        disabled={busy || added || failed}
        onClick={onImport}
        title={
          failed
            ? "This edition could not be imported"
            : added
              ? "Already in your library"
              : state === "pending"
                ? "Still preparing - it will appear in your library"
                : undefined
        }
      >
        {added ? (
          <>
            <Check className="h-3.5 w-3.5" aria-hidden />
            In library
          </>
        ) : failed ? (
          "Unavailable"
        ) : busy ? (
          <>
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            {progress ? `Preparing ${progress}` : "Preparing…"}
          </>
        ) : (
          "Import"
        )}
      </button>
    </li>
  );
}
