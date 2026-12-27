;;; my-forge-ediff-review-model-test.el --- Tests for review model -*- lexical-binding: t; -*-

;;; Commentary:
;; ERT tests for the pure data-model helpers in
;; `my-forge-ediff-review-model'.  These helpers have no dependency on
;; magit/forge/ghub, so they can be exercised in batch with:
;;
;;   emacs -batch -L lisp -l tests/my-forge-ediff-review-model-test.el \
;;     -f ert-run-tests-batch-and-exit

;;; Code:

(require 'ert)
(require 'my-forge-ediff-review-model)

;;;; Reviewed flag (per-file path set)

(ert-deftest review-model-should-report-not-reviewed-when-absent ()
  (should-not (my-forge-ediff-review-model-reviewed-p '() "a.el"))
  (should-not (my-forge-ediff-review-model-reviewed-p '("b.el") "a.el")))

(ert-deftest review-model-should-report-reviewed-when-present ()
  (should (my-forge-ediff-review-model-reviewed-p '("a.el" "b.el") "a.el")))

(ert-deftest review-model-toggle-should-add-missing-path ()
  (should (equal '("a.el")
                 (my-forge-ediff-review-model-toggle-reviewed '() "a.el"))))

(ert-deftest review-model-toggle-should-remove-present-path ()
  (should (equal '("b.el")
                 (my-forge-ediff-review-model-toggle-reviewed
                  '("a.el" "b.el") "a.el"))))

(ert-deftest review-model-toggle-should-not-mutate-input ()
  (let ((original '("a.el")))
    (my-forge-ediff-review-model-toggle-reviewed original "b.el")
    (should (equal '("a.el") original))))

;;;; Entry lookup (comments and memos share this shape)

(defun review-model-test--entry (path line side body)
  "Build a test entry plist."
  (list :path path :line line :side side :body body))

(ert-deftest review-model-find-entry-should-match-path-line-side ()
  (let* ((target (review-model-test--entry "a.el" 10 "RIGHT" "hi"))
         (entries (list target
                        (review-model-test--entry "a.el" 11 "RIGHT" "no")
                        (review-model-test--entry "a.el" 10 "LEFT" "no"))))
    (should (eq target
                (my-forge-ediff-review-model-find-entry
                 entries "a.el" 10 "RIGHT")))))

(ert-deftest review-model-find-entry-should-return-nil-when-absent ()
  (should-not (my-forge-ediff-review-model-find-entry
               (list (review-model-test--entry "a.el" 10 "RIGHT" "hi"))
               "a.el" 99 "RIGHT")))

(ert-deftest review-model-remove-entry-should-drop-only-target ()
  (let* ((keep (review-model-test--entry "a.el" 11 "RIGHT" "keep"))
         (drop (review-model-test--entry "a.el" 10 "RIGHT" "drop"))
         (entries (list drop keep)))
    (should (equal (list keep)
                   (my-forge-ediff-review-model-remove-entry entries drop)))))

;;;; Per-file counts and per-side filtering

(ert-deftest review-model-count-for-file-should-count-both-sides ()
  (let ((entries (list (review-model-test--entry "a.el" 1 "LEFT" "x")
                       (review-model-test--entry "a.el" 2 "RIGHT" "y")
                       (review-model-test--entry "b.el" 3 "RIGHT" "z"))))
    (should (= 2 (my-forge-ediff-review-model-count-for-file entries "a.el")))
    (should (= 1 (my-forge-ediff-review-model-count-for-file entries "b.el")))
    (should (= 0 (my-forge-ediff-review-model-count-for-file entries "c.el")))))

(ert-deftest review-model-entries-for-side-should-filter-path-and-side ()
  (let* ((match (review-model-test--entry "a.el" 2 "RIGHT" "y"))
         (entries (list (review-model-test--entry "a.el" 1 "LEFT" "x")
                        match
                        (review-model-test--entry "b.el" 2 "RIGHT" "z"))))
    (should (equal (list match)
                   (my-forge-ediff-review-model-entries-for-side
                    entries "a.el" "RIGHT")))))

;;;; Annotated-line navigation

(ert-deftest review-model-annotated-lines-should-sort-and-dedupe ()
  "One line carrying a comment and a memo is still one stop."
  (let ((entries (list (review-model-test--entry "a.el" 12 "RIGHT" "x")
                       (review-model-test--entry "a.el" 5 "RIGHT" "y")
                       (review-model-test--entry "a.el" 5 "RIGHT" "z"))))
    (should (equal '(5 12)
                   (my-forge-ediff-review-model-annotated-lines
                    entries "a.el" "RIGHT")))))

(ert-deftest review-model-annotated-lines-should-respect-path-and-side ()
  (let ((entries (list (review-model-test--entry "a.el" 5 "RIGHT" "x")
                       (review-model-test--entry "a.el" 7 "LEFT" "y")
                       (review-model-test--entry "b.el" 9 "RIGHT" "z"))))
    (should (equal '(5) (my-forge-ediff-review-model-annotated-lines
                         entries "a.el" "RIGHT")))
    (should (equal '(7) (my-forge-ediff-review-model-annotated-lines
                         entries "a.el" "LEFT")))))

(ert-deftest review-model-line-after-should-find-the-next-one ()
  (should (= 12 (my-forge-ediff-review-model-line-after '(5 12 20) 5)))
  (should (= 5 (my-forge-ediff-review-model-line-after '(5 12 20) 1))))

(ert-deftest review-model-line-after-should-wrap-past-the-last ()
  (should (= 5 (my-forge-ediff-review-model-line-after '(5 12 20) 20)))
  (should (= 5 (my-forge-ediff-review-model-line-after '(5 12 20) 99))))

(ert-deftest review-model-line-before-should-find-the-previous-one ()
  (should (= 5 (my-forge-ediff-review-model-line-before '(5 12 20) 12)))
  (should (= 20 (my-forge-ediff-review-model-line-before '(5 12 20) 99))))

(ert-deftest review-model-line-before-should-wrap-past-the-first ()
  (should (= 20 (my-forge-ediff-review-model-line-before '(5 12 20) 5)))
  (should (= 20 (my-forge-ediff-review-model-line-before '(5 12 20) 1))))

(ert-deftest review-model-line-navigation-should-be-nil-without-lines ()
  (should-not (my-forge-ediff-review-model-line-after nil 3))
  (should-not (my-forge-ediff-review-model-line-before nil 3)))

;;;; Sidebar line formatting

(ert-deftest review-model-format-line-should-mark-current-file ()
  (let ((line (my-forge-ediff-review-model-format-file-line
               "a.el" t nil 0 0)))
    (should (string-prefix-p ">" line))))

(ert-deftest review-model-format-line-should-not-mark-other-files ()
  (let ((line (my-forge-ediff-review-model-format-file-line
               "a.el" nil nil 0 0)))
    (should-not (string-prefix-p ">" (string-trim-left line)))
    (should (string-match-p "a.el" line))))

(ert-deftest review-model-format-line-should-show-reviewed-checkbox ()
  (should (string-match-p "\\[x\\]"
                          (my-forge-ediff-review-model-format-file-line
                           "a.el" nil t 0 0)))
  (should (string-match-p "\\[ \\]"
                          (my-forge-ediff-review-model-format-file-line
                           "a.el" nil nil 0 0))))

(ert-deftest review-model-format-line-should-show-counts-when-nonzero ()
  (let ((line (my-forge-ediff-review-model-format-file-line
               "a.el" nil nil 2 1)))
    (should (string-match-p "2c" line))
    (should (string-match-p "1m" line))))

(ert-deftest review-model-format-line-should-hide-counts-when-zero ()
  (let ((line (my-forge-ediff-review-model-format-file-line
               "a.el" nil nil 0 0)))
    (should-not (string-match-p "0c" line))
    (should-not (string-match-p "0m" line))))

;;;; Existing-thread counts per file

(defun review-model-test--thread-entry (path thread-id resolved)
  "Build an existing-comment entry on PATH in THREAD-ID with RESOLVED."
  (list :path path :line 1 :side "RIGHT" :body "x"
        :thread-id thread-id :resolved resolved))

(ert-deftest review-model-count-threads-should-count-each-thread-once ()
  "A thread with several replies is one thread\u2019s worth of attention."
  (let ((entries (list (review-model-test--thread-entry "a.el" "T1" nil)
                       (review-model-test--thread-entry "a.el" "T1" nil)
                       (review-model-test--thread-entry "a.el" "T2" t))))
    (should (equal '(2 . 1)
                   (my-forge-ediff-review-model-count-threads-for-file
                    entries "a.el")))))

(ert-deftest review-model-count-threads-should-ignore-other-files ()
  (let ((entries (list (review-model-test--thread-entry "a.el" "T1" nil)
                       (review-model-test--thread-entry "b.el" "T2" nil))))
    (should (equal '(1 . 1)
                   (my-forge-ediff-review-model-count-threads-for-file
                    entries "b.el")))))

(ert-deftest review-model-count-threads-should-be-zero-when-absent ()
  (should (equal '(0 . 0)
                 (my-forge-ediff-review-model-count-threads-for-file
                  nil "a.el"))))

(ert-deftest review-model-count-threads-should-report-all-resolved ()
  (let ((entries (list (review-model-test--thread-entry "a.el" "T1" t)
                       (review-model-test--thread-entry "a.el" "T2" t))))
    (should (equal '(2 . 0)
                   (my-forge-ediff-review-model-count-threads-for-file
                    entries "a.el")))))

(ert-deftest review-model-format-line-should-show-thread-counts ()
  (should (string-suffix-p "a.el [2c/1m/3t/1u]"
                           (my-forge-ediff-review-model-format-file-line
                            "a.el" nil nil 2 1 3 1))))

(ert-deftest review-model-format-line-should-drop-zero-count-fields ()
  "Only the counts that carry information are shown."
  (should (string-suffix-p "a.el [3t/1u]"
                           (my-forge-ediff-review-model-format-file-line
                            "a.el" nil nil 0 0 3 1)))
  (should (string-suffix-p "a.el [2c]"
                           (my-forge-ediff-review-model-format-file-line
                            "a.el" nil nil 2 0 0 0)))
  (should (string-suffix-p "a.el [3t]"
                           (my-forge-ediff-review-model-format-file-line
                            "a.el" nil nil 0 0 3 0))))

(ert-deftest review-model-format-line-should-stay-quiet-when-all-zero ()
  (should (string-suffix-p "a.el"
                           (my-forge-ediff-review-model-format-file-line
                            "a.el" nil nil 0 0 0 0))))

;;;; Diff stats

(ert-deftest review-model-numstat-should-count-lines-per-file ()
  (should (equal '(("a.el" :kind lines :added 12 :deleted 3))
                 (my-forge-ediff-review-model-parse-numstat
                  "12\t3\ta.el\0"))))

(ert-deftest review-model-numstat-should-mark-binary-files ()
  "git prints a dash for both counts when it cannot count lines."
  (should (equal '(("logo.png" :kind binary))
                 (my-forge-ediff-review-model-parse-numstat
                  "-\t-\tlogo.png\0"))))

(ert-deftest review-model-numstat-should-key-a-rename-by-its-new-path ()
  "The sidebar lists a renamed file under its new path."
  (should (equal '(("new.el" :kind lines :added 5 :deleted 1)
                   ("b.el" :kind lines :added 1 :deleted 0))
                 (my-forge-ediff-review-model-parse-numstat
                  "5\t1\t\0old.el\0new.el\0001\t0\tb.el\0"))))

(ert-deftest review-model-numstat-should-be-empty-for-no-output ()
  (should-not (my-forge-ediff-review-model-parse-numstat "")))

(ert-deftest review-model-file-line-should-put-the-diffstat-after-the-path ()
  (should (equal "  [ ] a.el +12 -3 [2c]"
                 (my-forge-ediff-review-model-format-file-line
                  "a.el" nil nil 2 0 0 0
                  '(:kind lines :added 12 :deleted 3)))))

(ert-deftest review-model-file-line-should-say-bin-for-a-binary-file ()
  (should (equal "  [ ] logo.png bin"
                 (my-forge-ediff-review-model-format-file-line
                  "logo.png" nil nil 0 0 0 0 '(:kind binary)))))

(ert-deftest review-model-file-line-should-color-added-and-deleted-counts ()
  (let ((line (my-forge-ediff-review-model-format-file-line
               "a.el" nil nil 0 0 0 0
               '(:kind lines :added 12 :deleted 3))))
    (should (equal '(my-forge-ediff-review-diffstat-added-face
                     my-forge-ediff-review-diffstat-deleted-face)
                   (list (get-text-property (string-search "+" line)
                                            'face line)
                         (get-text-property (string-search "-3" line)
                                            'face line))))))

;;;; Commit history

(ert-deftest review-model-parse-commit-line-should-split-on-nul ()
  (let ((commit (my-forge-ediff-review-model-parse-commit-line
                 "abc1234\0Fix the frobnicator")))
    (should (equal "abc1234" (plist-get commit :hash)))
    (should (equal "Fix the frobnicator" (plist-get commit :subject)))))

(ert-deftest review-model-parse-commit-line-should-reject-line-without-nul ()
  (should-not (my-forge-ediff-review-model-parse-commit-line "not a commit"))
  (should-not (my-forge-ediff-review-model-parse-commit-line nil)))

(ert-deftest review-model-format-commit-line-should-show-hash-and-subject ()
  (let ((line (my-forge-ediff-review-model-format-commit-line
               "abc1234" "Fix the frobnicator")))
    (should (string-match-p "abc1234" line))
    (should (string-match-p "Fix the frobnicator" line))))

(ert-deftest review-model-format-commit-line-should-align-with-file-lines ()
  ;; Same two-column indent as a non-current file line's pointer gutter.
  (should (string-prefix-p "  " (my-forge-ediff-review-model-format-commit-line
                                 "abc1234" "subject"))))

;;;; GitHub review payload (memos must never reach this)

(ert-deftest review-model-payload-should-build-comment-vector ()
  (let* ((comments (list (review-model-test--entry "a.el" 10 "RIGHT" "body")))
         (payload (my-forge-ediff-review-model-payload-comments comments)))
    (should (vectorp payload))
    (should (= 1 (length payload)))
    (let ((c (aref payload 0)))
      (should (equal "a.el" (alist-get 'path c)))
      (should (= 10 (alist-get 'line c)))
      (should (equal "RIGHT" (alist-get 'side c)))
      (should (equal "body" (alist-get 'body c))))))

;;;; Existing review thread parsing (GitHub GraphQL response)

(defun my-forge-ediff-review-model-test--threads-response (thread-nodes)
  "Wrap THREAD-NODES in the reviewThreads GraphQL response envelope."
  `((data
     (repository
      (pullRequest
       (reviewThreads
        (nodes . ,thread-nodes)))))))

(defun my-forge-ediff-review-model-test--comment (body author &optional created-at)
  "Build one review comment node carrying BODY, AUTHOR login and CREATED-AT.
GitHub exposes `path'/`line'/`diffSide' on the thread, so a comment node
holds only the body, author and (when given) the ISO8601 `createdAt'."
  `((body . ,body)
    ,@(when created-at `((createdAt . ,created-at)))
    (author (login . ,author))))

(defun my-forge-ediff-review-model-test--thread (resolved location comment-nodes)
  "Build one reviewThread node with RESOLVED, LOCATION and COMMENT-NODES.
LOCATION is an alist providing the thread-level `path', `line',
`originalLine' and `diffSide' fields."
  `((isResolved . ,resolved)
    ,@location
    (comments (nodes . ,comment-nodes))))

(ert-deftest review-model-should-parse-a-review-comment-into-an-entry ()
  (let* ((response
          (my-forge-ediff-review-model-test--threads-response
           (vector
            (my-forge-ediff-review-model-test--thread
             :json-false
             '((path . "src/a.el") (line . 12) (originalLine . 9)
               (diffSide . "RIGHT"))
             (vector (my-forge-ediff-review-model-test--comment
                      "looks off" "octocat"))))))
         (entries (my-forge-ediff-review-model-parse-review-threads response))
         (entry (car entries)))
    (should (= 1 (length entries)))
    (should (equal "src/a.el" (plist-get entry :path)))
    (should (= 12 (plist-get entry :line)))
    (should (equal "RIGHT" (plist-get entry :side)))
    (should (equal "looks off" (plist-get entry :body)))
    (should (equal "octocat" (plist-get entry :author)))
    (should-not (plist-get entry :resolved))))

(ert-deftest review-model-should-fall-back-to-original-line-when-line-null ()
  (let* ((response
          (my-forge-ediff-review-model-test--threads-response
           (vector
            (my-forge-ediff-review-model-test--thread
             :json-false
             '((path . "a.el") (line) (originalLine . 7) (diffSide . "LEFT"))
             (vector (my-forge-ediff-review-model-test--comment "x" "u"))))))
         (entry (car (my-forge-ediff-review-model-parse-review-threads
                      response))))
    (should (= 7 (plist-get entry :line)))))

(ert-deftest review-model-should-mark-entry-resolved ()
  (let* ((response
          (my-forge-ediff-review-model-test--threads-response
           (vector
            (my-forge-ediff-review-model-test--thread
             t
             '((path . "a.el") (line . 1) (diffSide . "RIGHT"))
             (vector (my-forge-ediff-review-model-test--comment "done" "u"))))))
         (entry (car (my-forge-ediff-review-model-parse-review-threads
                      response))))
    (should (plist-get entry :resolved))))

(ert-deftest review-model-should-skip-thread-without-line ()
  (let* ((response
          (my-forge-ediff-review-model-test--threads-response
           (vector
            (my-forge-ediff-review-model-test--thread
             :json-false
             '((path . "a.el") (line) (originalLine) (diffSide . "RIGHT"))
             (vector (my-forge-ediff-review-model-test--comment
                      "outdated" "u"))))))
         (entries (my-forge-ediff-review-model-parse-review-threads
                   response)))
    (should (null entries))))

(ert-deftest review-model-should-return-empty-for-no-threads ()
  (should (null (my-forge-ediff-review-model-parse-review-threads
                 (my-forge-ediff-review-model-test--threads-response
                  (vector))))))

(ert-deftest review-model-should-parse-ghub-async-callback-root ()
  ;; `ghub-graphql' hands its async callback the root cons `(data . PAYLOAD)'
  ;; rather than the fully wrapped `((data . PAYLOAD))' alist, so the parser
  ;; must accept both or existing comments silently never overlay.
  (let* ((wrapped
          (my-forge-ediff-review-model-test--threads-response
           (vector
            (my-forge-ediff-review-model-test--thread
             :json-false
             '((path . "a.el") (line . 3) (diffSide . "RIGHT"))
             (vector (my-forge-ediff-review-model-test--comment "hi" "me"))))))
         (async-root (car wrapped))
         (entries (my-forge-ediff-review-model-parse-review-threads
                   async-root))
         (entry (car entries)))
    (should (eq 'data (car-safe async-root)))
    (should (= 1 (length entries)))
    (should (equal "a.el" (plist-get entry :path)))
    (should (= 3 (plist-get entry :line)))
    (should (equal "RIGHT" (plist-get entry :side)))))

(ert-deftest review-model-should-carry-thread-and-reply-target ()
  ;; The thread id and the first comment's databaseId let later replies
  ;; target the right thread; both comments in a thread share the reply
  ;; target.  Location lives on the thread, so the comment nodes only carry
  ;; databaseId, body and author.
  (let* ((thread
          `((id . "THREAD_kw1")
            (isResolved . :json-false)
            (path . "a.el") (line . 3) (diffSide . "RIGHT")
            (comments
             (nodes . ,(vector
                        '((databaseId . 555) (body . "first")
                          (author (login . "u")))
                        '((databaseId . 556) (body . "second")
                          (author (login . "v"))))))))
         (response (my-forge-ediff-review-model-test--threads-response
                    (vector thread)))
         (entries (my-forge-ediff-review-model-parse-review-threads response)))
    (should (= 2 (length entries)))
    (should (equal "THREAD_kw1" (plist-get (car entries) :thread-id)))
    (should (= 555 (plist-get (car entries) :reply-to-id)))
    (should (= 555 (plist-get (cadr entries) :reply-to-id)))))

(ert-deftest review-model-should-parse-comment-created-at ()
  (let* ((response
          (my-forge-ediff-review-model-test--threads-response
           (vector
            (my-forge-ediff-review-model-test--thread
             :json-false
             '((path . "a.el") (line . 3) (diffSide . "RIGHT"))
             (vector (my-forge-ediff-review-model-test--comment
                      "hi" "octocat" "2026-01-15T10:30:00Z"))))))
         (entry (car (my-forge-ediff-review-model-parse-review-threads
                      response))))
    (should (equal "2026-01-15T10:30:00Z" (plist-get entry :created-at)))))

;;;; PR description formatting

(ert-deftest review-model-format-description-should-include-title-and-body ()
  (let ((text (my-forge-ediff-review-model-format-description
               42 "Add feature" "This PR adds a feature.\n\nDetails here.")))
    (should (string-match-p "# PR #42: Add feature" text))
    (should (string-match-p "This PR adds a feature\\." text))
    (should (string-match-p "Details here\\." text))))

(ert-deftest review-model-format-description-should-placeholder-nil-body ()
  (should (string-match-p "(no description)"
                          (my-forge-ediff-review-model-format-description
                           1 "Title" nil))))

(ert-deftest review-model-format-description-should-placeholder-blank-body ()
  (should (string-match-p "(no description)"
                          (my-forge-ediff-review-model-format-description
                           1 "Title" "  \n \t ")))
  (should (string-match-p "(no description)"
                          (my-forge-ediff-review-model-format-description
                           1 "Title" ""))))

(ert-deftest review-model-format-description-should-tolerate-nil-title ()
  (should (string-match-p "# PR #7: "
                          (my-forge-ediff-review-model-format-description
                           7 nil "body"))))

;;;; Timestamp formatting

(ert-deftest review-model-format-time-should-format-iso ()
  ;; Pin the zone so the local rendering is deterministic under any TZ.
  (let ((process-environment (cons "TZ=UTC" process-environment)))
    (should (equal "2026-01-15 10:30"
                   (my-forge-ediff-review-model-format-time
                    "2026-01-15T10:30:00Z")))))

(ert-deftest review-model-format-time-should-be-empty-for-nil-or-blank ()
  (should (equal "" (my-forge-ediff-review-model-format-time nil)))
  (should (equal "" (my-forge-ediff-review-model-format-time ""))))

(ert-deftest review-model-format-time-should-be-empty-for-garbage ()
  "An unparsable timestamp must not abort the render of a whole buffer."
  (should (equal "" (my-forge-ediff-review-model-format-time "not a date")))
  (should (equal "" (my-forge-ediff-review-model-format-time "2026-13-45"))))

;;;; Card text padding and wrapping

(ert-deftest review-model-pad-should-fill-to-width ()
  (should (equal "ab   " (my-forge-ediff-review-model--pad "ab" 5)))
  (should (= 5 (string-width (my-forge-ediff-review-model--pad "ab" 5)))))

(ert-deftest review-model-pad-should-not-shrink-long-strings ()
  (should (equal "abcdef" (my-forge-ediff-review-model--pad "abcdef" 3))))

(ert-deftest review-model-pad-should-count-wide-glyphs-as-two ()
  ;; A full-width character occupies two columns, so only one pad space
  ;; is needed to reach width 4.
  (should (= 4 (string-width (my-forge-ediff-review-model--pad "あ" 4)))))

(ert-deftest review-model-wrap-should-not-exceed-width ()
  (let ((lines (my-forge-ediff-review-model--wrap-text
                "the quick brown fox jumps over the lazy dog" 12)))
    (dolist (l lines)
      (should (<= (string-width l) 12)))))

(ert-deftest review-model-wrap-should-keep-blank-paragraph-lines ()
  (let ((lines (my-forge-ediff-review-model--wrap-text "a\n\nb" 20)))
    (should (member "" lines))))

(ert-deftest review-model-wrap-should-emit-overlong-word-alone ()
  (let ((lines (my-forge-ediff-review-model--wrap-text
                "short verylongwordthatexceeds end" 8)))
    (should (member "verylongwordthatexceeds" lines))))

;;;; Card rendering

(ert-deftest review-model-card-should-be-a-rectangle ()
  ;; Every visual line must share the same display width so the background
  ;; face paints a clean rectangle (the annotate.el invariant).
  (let* ((card (my-forge-ediff-review-model-format-card
                "◈" "octocat  2026-01-15 10:30 (resolved)"
                "line one\n\ntwo two two" 40))
         (widths (mapcar #'string-width (split-string card "\n"))))
    (should (= 1 (length (delete-dups (copy-sequence widths)))))))

(ert-deftest review-model-card-should-contain-glyph-and-header ()
  (let ((card (my-forge-ediff-review-model-format-card
               "◈" "octocat" "body" 40)))
    (should (string-match-p "◈" card))
    (should (string-match-p "octocat" card))))

(ert-deftest review-model-card-should-render-borders-even-when-empty ()
  (let ((card (my-forge-ediff-review-model-format-card "◈" "octocat" "" 40)))
    (should (string-prefix-p "╭" card))
    (should (string-suffix-p "╯" (car (last (split-string card "\n")))))))

(ert-deftest review-model-card-line-count-should-match-body ()
  ;; 3 chrome lines (top, header, separator) + N body lines + 1 bottom.
  (let* ((card (my-forge-ediff-review-model-format-card
                "◈" "h" "a\nb\nc" 40))
         (lines (split-string card "\n")))
    (should (= (+ 3 3 1) (length lines)))))

(ert-deftest review-model-card-collapsed-should-be-one-line ()
  (let ((card (my-forge-ediff-review-model-format-card
               "✎" "Comment" "first line\nsecond line" 40 t)))
    (should-not (string-match-p "\n" card))
    (should (string-match-p "first line" card))
    ;; A fold affordance marks it as collapsed, not broken.
    (should (string-match-p "▸" card))))

(ert-deftest review-model-collapsed-summary-should-mark-hidden-lines ()
  ;; A multi-line body gets a trailing ellipsis; a single-line body does not.
  (should (string-suffix-p
           "…" (my-forge-ediff-review-model--card-summary
                "✎" "Comment" "one\ntwo")))
  (should-not (string-suffix-p
               "…" (my-forge-ediff-review-model--card-summary
                    "✎" "Comment" "only one line"))))

;;;; Card rendering (golden — exact input/output)

;; These pin the full rendered layout byte-for-byte so any change to the
;; box drawing, padding, wrapping or fold summary is caught, not just its
;; prefix.  Regenerate with scripts if the layout is intentionally changed.

(ert-deftest review-model-card-golden-expanded-single-line-body ()
  (should (equal
           (my-forge-ediff-review-model-format-card "✎" "Comment" "hi there" 10 nil)
           "╭────────────╮
│ ✎ Comment  │
├────────────┤
│ hi there   │
╰────────────╯")))

(ert-deftest review-model-card-golden-expanded-body-wraps-to-width ()
  (should (equal
           (my-forge-ediff-review-model-format-card "✎" "Comment" "the quick brown fox jumps" 10 nil)
           "╭────────────╮
│ ✎ Comment  │
├────────────┤
│ the quick  │
│ brown fox  │
│ jumps      │
╰────────────╯")))

(ert-deftest review-model-card-golden-expanded-preserves-blank-paragraph-line ()
  (should (equal
           (my-forge-ediff-review-model-format-card "◈" "octocat" "para one\n\npara two" 12 nil)
           "╭──────────────╮
│ ◈ octocat    │
├──────────────┤
│ para one     │
│              │
│ para two     │
╰──────────────╯")))

(ert-deftest review-model-card-golden-expanded-grows-when-header-wider-than-width ()
  (should (equal
           (my-forge-ediff-review-model-format-card "◈" "verylongauthor 2026-01-15 10:30" "hi" 8 nil)
           "╭───────────────────────────────────╮
│ ◈ verylongauthor 2026-01-15 10:30 │
├───────────────────────────────────┤
│ hi                                │
╰───────────────────────────────────╯")))

(ert-deftest review-model-card-golden-expanded-empty-body ()
  (should (equal
           (my-forge-ediff-review-model-format-card "✎" "Comment" "" 10 nil)
           "╭────────────╮
│ ✎ Comment  │
├────────────┤
│            │
╰────────────╯")))

(ert-deftest review-model-card-golden-collapsed-multi-line ()
  (should (equal
           (my-forge-ediff-review-model-format-card "✎" "Comment" "first line\nsecond" 20 t)
           "▸ ✎ Comment: first lin… ")))

(ert-deftest review-model-card-golden-collapsed-single-line ()
  (should (equal
           (my-forge-ediff-review-model-format-card "▤" "Memo" "just one" 20 t)
           "▸ ▤ Memo: just one      ")))

;;;; Submitted reviews and the merged timeline

(defun review-model-test--review (author state &optional body submitted-at)
  "Build one review node from AUTHOR, STATE, BODY and SUBMITTED-AT."
  `((id . "PRR_1")
    (state . ,state)
    (body . ,(or body ""))
    ,@(when submitted-at `((submittedAt . ,submitted-at)))
    (author (login . ,author))))

(ert-deftest review-model-reviews-should-drop-pending ()
  "PENDING is the viewer's own unsubmitted draft; GitHub does not show it."
  (let ((reviews (my-forge-ediff-review-model-parse-review-nodes
                  (list (review-model-test--review "alice" "APPROVED")
                        (review-model-test--review "me" "PENDING" "draft")))))
    (should (= 1 (length reviews)))
    (should (equal "alice" (plist-get (car reviews) :author)))))

(ert-deftest review-model-reviews-should-carry-state-and-time ()
  (let ((review (car (my-forge-ediff-review-model-parse-review-nodes
                      (list (review-model-test--review
                             "bob" "CHANGES_REQUESTED" "no"
                             "2026-01-16T09:00:00Z"))))))
    (should (equal "CHANGES_REQUESTED" (plist-get review :state)))
    (should (equal "no" (plist-get review :body)))
    (should (equal "2026-01-16T09:00:00Z" (plist-get review :created-at)))))

(ert-deftest review-model-verdict-should-read-as-english ()
  (should (equal "approved"
                 (my-forge-ediff-review-model--review-verdict "APPROVED")))
  (should (equal "requested changes"
                 (my-forge-ediff-review-model--review-verdict
                  "CHANGES_REQUESTED"))))

(ert-deftest review-model-verdict-should-soften-an-unknown-state ()
  "A state GitHub adds later still reads as English rather than shouting."
  (should (equal "some new state"
                 (my-forge-ediff-review-model--review-verdict
                  "SOME_NEW_STATE"))))

(ert-deftest review-model-decision-should-come-from-the-response ()
  (should (equal "CHANGES_REQUESTED"
                 (my-forge-ediff-review-model-parse-review-decision
                  '((data (repository
                           (pullRequest
                            (reviewDecision . "CHANGES_REQUESTED")))))))))

(ert-deftest review-model-decision-should-be-nil-when-absent ()
  "A PR with no reviews has no decision, and null must not render as one."
  (should-not (my-forge-ediff-review-model-parse-review-decision
               '((data (repository (pullRequest (reviewDecision . nil)))))))
  (should-not (my-forge-ediff-review-model-parse-review-decision
               '((data (repository (pullRequest)))))))

(ert-deftest review-model-timeline-should-order-by-time ()
  "A review answering a later comment would be a non-sequitur out of order."
  (let ((timeline (my-forge-ediff-review-model-merge-timeline
                   (list (list :author "alice" :created-at "2026-01-15T00:00:00Z")
                         (list :author "carol" :created-at "2026-01-17T00:00:00Z"))
                   (list (list :author "bob" :created-at "2026-01-16T00:00:00Z")))))
    (should (equal '("alice" "bob" "carol")
                   (mapcar (lambda (e) (plist-get e :author)) timeline)))))

(ert-deftest review-model-timeline-should-stamp-the-kind ()
  (let ((timeline (my-forge-ediff-review-model-merge-timeline
                   (list (list :author "alice" :created-at "2026-01-15T00:00:00Z"))
                   (list (list :author "bob" :created-at "2026-01-16T00:00:00Z")))))
    (should (equal '(comment review)
                   (mapcar (lambda (e) (plist-get e :kind)) timeline)))))

(ert-deftest review-model-timeline-should-put-undated-entries-last ()
  "An entry with no timestamp is still something somebody said."
  (let ((timeline (my-forge-ediff-review-model-merge-timeline
                   (list (list :author "undated")
                         (list :author "alice" :created-at "2026-01-15T00:00:00Z"))
                   nil)))
    (should (equal '("alice" "undated")
                   (mapcar (lambda (e) (plist-get e :author)) timeline)))))

(ert-deftest review-model-timeline-should-not-mutate-its-input ()
  (let* ((comment (list :author "alice" :created-at "2026-01-15T00:00:00Z"))
         (comments (list comment)))
    (my-forge-ediff-review-model-merge-timeline comments nil)
    (should-not (plist-get comment :kind))))

(ert-deftest review-model-conversation-should-show-a-bodyless-approval ()
  "An approval with no body is the common case and needs no empty section."
  (let ((text (my-forge-ediff-review-model-format-conversation
               7 "T" "B." nil
               (list (list :author "bob" :state "APPROVED" :body "")))))
    (should (string-match-p "^### bob approved$" text))))

(ert-deftest review-model-conversation-should-show-a-review-body ()
  (let ((text (my-forge-ediff-review-model-format-conversation
               7 "T" "B." nil
               (list (list :author "dave" :state "CHANGES_REQUESTED"
                           :body "Please split this.")))))
    (should (string-match-p "^### dave requested changes$" text))
    (should (string-match-p "^Please split this\\.$" text))))

(ert-deftest review-model-conversation-should-state-the-decision ()
  (should (string-match-p
           "^Review decision: changes requested$"
           (my-forge-ediff-review-model-format-conversation
            7 "T" "B." nil nil "CHANGES_REQUESTED"))))

(ert-deftest review-model-conversation-should-omit-a-missing-decision ()
  (should-not (string-match-p
               "Review decision"
               (my-forge-ediff-review-model-format-conversation
                7 "T" "B." nil nil nil))))

(ert-deftest review-model-conversation-should-count-comments-and-reviews ()
  (should (string-match-p
           "^## Conversation (3)$"
           (my-forge-ediff-review-model-format-conversation
            7 "T" "B."
            (list (list :author "a" :body "x" :created-at "2026-01-15T00:00:00Z")
                  (list :author "b" :body "y" :created-at "2026-01-17T00:00:00Z"))
            (list (list :author "c" :state "APPROVED"
                        :created-at "2026-01-16T00:00:00Z"))))))

;;;; Outdated threads

(ert-deftest review-model-thread-should-not-be-outdated-by-default ()
  (let ((entries (my-forge-ediff-review-model-parse-review-threads
                  (my-forge-ediff-review-model-test--threads-response
                   (list (my-forge-ediff-review-model-test--thread
                          nil '((path . "a.el") (line . 12) (diffSide . "RIGHT"))
                          (list (my-forge-ediff-review-model-test--comment
                                 "body" "alice"))))))))
    (should-not (plist-get (car entries) :outdated))))

(ert-deftest review-model-thread-should-be-outdated-when-github-says-so ()
  (let ((entries (my-forge-ediff-review-model-parse-review-threads
                  (my-forge-ediff-review-model-test--threads-response
                   (list (my-forge-ediff-review-model-test--thread
                          nil '((isOutdated . t) (path . "a.el") (line . 12)
                                (diffSide . "RIGHT"))
                          (list (my-forge-ediff-review-model-test--comment
                                 "body" "alice"))))))))
    (should (plist-get (car entries) :outdated))))

(ert-deftest review-model-thread-should-be-outdated-when-line-fell-back ()
  "No current line means :line came from an older head, trustworthy or not."
  (let ((entries (my-forge-ediff-review-model-parse-review-threads
                  (my-forge-ediff-review-model-test--threads-response
                   (list (my-forge-ediff-review-model-test--thread
                          nil '((path . "a.el") (originalLine . 40)
                                (diffSide . "RIGHT"))
                          (list (my-forge-ediff-review-model-test--comment
                                 "body" "alice"))))))))
    (should (plist-get (car entries) :outdated))
    (should (= 40 (plist-get (car entries) :line)))))

(ert-deftest review-model-thread-should-treat-json-false-as-current ()
  "A JSON false must not read as truth the way any non-nil value would."
  (let ((entries (my-forge-ediff-review-model-parse-review-threads
                  (my-forge-ediff-review-model-test--threads-response
                   (list (my-forge-ediff-review-model-test--thread
                          nil '((isOutdated . :json-false) (path . "a.el")
                                (line . 12) (diffSide . "RIGHT"))
                          (list (my-forge-ediff-review-model-test--comment
                                 "body" "alice"))))))))
    (should-not (plist-get (car entries) :outdated))))

;;;; Reactions

(defun review-model-test--reaction-groups (&rest pairs)
  "Build a reactionGroups field from PAIRS of (CONTENT . COUNT)."
  `((reactionGroups
     . ,(mapcar (lambda (pair)
                  `((content . ,(car pair))
                    (reactors (totalCount . ,(cdr pair)))))
                pairs))))

(ert-deftest review-model-reactions-should-drop-empty-groups ()
  "GitHub returns every content type on every comment, mostly at zero."
  (should (equal (list (cons "\N{THUMBS UP SIGN}" 3))
                 (my-forge-ediff-review-model-parse-reactions
                  (review-model-test--reaction-groups
                   '("THUMBS_UP" . 3) '("EYES" . 0) '("HEART" . 0))))))

(ert-deftest review-model-reactions-should-keep-every-nonempty-group ()
  (should (equal (list (cons "\N{THUMBS UP SIGN}" 3)
                       (cons "\N{HEAVY BLACK HEART}" 1))
                 (my-forge-ediff-review-model-parse-reactions
                  (review-model-test--reaction-groups
                   '("THUMBS_UP" . 3) '("HEART" . 1))))))

(ert-deftest review-model-reactions-should-drop-unknown-content ()
  "A reaction type GitHub adds later shows nothing rather than breaking."
  (should-not (my-forge-ediff-review-model-parse-reactions
               (review-model-test--reaction-groups '("BRAND_NEW" . 2)))))

(ert-deftest review-model-reactions-should-be-empty-without-the-field ()
  (should-not (my-forge-ediff-review-model-parse-reactions
               '((body . "no reactions")))))

(ert-deftest review-model-format-reactions-should-be-empty-for-none ()
  (should (equal "" (my-forge-ediff-review-model-format-reactions nil))))

(ert-deftest review-model-format-reactions-should-list-counts ()
  (should (equal (concat "\N{THUMBS UP SIGN} 3  \N{ROCKET} 1")
                 (my-forge-ediff-review-model-format-reactions
                  (list (cons "\N{THUMBS UP SIGN}" 3)
                        (cons "\N{ROCKET}" 1))))))

(ert-deftest review-model-append-reactions-should-leave-body-alone ()
  (should (equal "body" (my-forge-ediff-review-model-append-reactions
                         "body" nil))))

(ert-deftest review-model-append-reactions-should-add-a-line ()
  (should (equal (concat "body\n\n\N{THUMBS UP SIGN} 2")
                 (my-forge-ediff-review-model-append-reactions
                  "body" (list (cons "\N{THUMBS UP SIGN}" 2))))))

(ert-deftest review-model-card-should-stay-rectangular-with-emoji ()
  "Emoji are two columns wide; the box must still paint as a rectangle."
  (let* ((card (my-forge-ediff-review-model-format-card
                "◈" "alice"
                (my-forge-ediff-review-model-append-reactions
                 "Looks good."
                 (list (cons "\N{THUMBS UP SIGN}" 3)
                       (cons "\N{HEAVY BLACK HEART}" 1)))
                30 nil))
         (widths (mapcar #'string-width (split-string card "\n"))))
    (should (apply #'= widths))))

(ert-deftest review-model-card-should-pin-the-right-border-to-a-column ()
  "GUI fonts draw emoji wider than `string-width' reports.
The space before each right border stretches to a fixed column, so the
border lines up whatever the content actually measures on screen."
  (let* ((card (my-forge-ediff-review-model-format-card
                "◈" "alice"
                (my-forge-ediff-review-model-append-reactions
                 "Looks good."
                 (list (cons "\N{THUMBS UP SIGN}" 3)))
                30 nil))
         (bordered-rows (seq-filter (lambda (row) (string-prefix-p "│" row))
                                    (split-string card "\n"))))
    (should (seq-every-p
             (lambda (row)
               (equal '(space :align-to 33)
                      (get-text-property (- (length row) 2) 'display row)))
             bordered-rows))))

(ert-deftest review-model-conversation-nodes-should-carry-reactions ()
  (let ((posts (my-forge-ediff-review-model-parse-conversation-nodes
                (list (append '((body . "hi") (author (login . "alice")))
                              (review-model-test--reaction-groups
                               '("HOORAY" . 2)))))))
    (should (equal (list (cons "\N{PARTY POPPER}" 2))
                   (plist-get (car posts) :reactions)))))

(ert-deftest review-model-conversation-should-show-reactions ()
  (let ((text (my-forge-ediff-review-model-format-conversation
               7 "T" "B."
               (list (list :author "alice" :body "hi"
                           :reactions (list (cons "\N{THUMBS UP SIGN}" 3)))))))
    (should (string-match-p "\N{THUMBS UP SIGN} 3" text))))

;;;; GraphQL connection walking and pagination

(defun review-model-test--connection (nodes &optional has-next cursor)
  "Wrap NODES in a pullRequest comments connection, with optional page info."
  `((data
     (repository
      (pullRequest
       (comments
        ,@(when has-next
            `((pageInfo (hasNextPage . t) (endCursor . ,cursor))))
        ,@(when (and (not has-next) cursor)
            `((pageInfo (hasNextPage . :json-false) (endCursor . ,cursor))))
        (nodes . ,nodes)))))))

(ert-deftest review-model-connection-should-walk-the-path ()
  (let ((connection (my-forge-ediff-review-model-connection
                     (review-model-test--connection '(((body . "hi"))))
                     '(repository pullRequest comments))))
    (should (equal '(((body . "hi")))
                   (my-forge-ediff-review-model-connection-nodes connection)))))

(ert-deftest review-model-connection-should-be-nil-for-a-missing-path ()
  (should-not (my-forge-ediff-review-model-connection
               (review-model-test--connection nil)
               '(repository pullRequest reviews))))

(ert-deftest review-model-connection-nodes-should-accept-a-vector ()
  (should (= 1 (length (my-forge-ediff-review-model-connection-nodes
                        '((nodes . [((body . "hi"))])))))))

(ert-deftest review-model-next-cursor-should-return-the-end-cursor ()
  (should (equal "C1"
                 (my-forge-ediff-review-model-next-cursor
                  (my-forge-ediff-review-model-connection
                   (review-model-test--connection nil t "C1")
                   '(repository pullRequest comments))))))

(ert-deftest review-model-next-cursor-should-be-nil-on-the-last-page ()
  (should-not (my-forge-ediff-review-model-next-cursor
               (my-forge-ediff-review-model-connection
                (review-model-test--connection nil nil "C1")
                '(repository pullRequest comments)))))

(ert-deftest review-model-next-cursor-should-be-nil-without-page-info ()
  "A connection fetched without pageInfo must read as complete, not loop."
  (should-not (my-forge-ediff-review-model-next-cursor
               (my-forge-ediff-review-model-connection
                (review-model-test--connection nil)
                '(repository pullRequest comments)))))

(ert-deftest review-model-should-parse-accumulated-conversation-nodes ()
  "The nodes entry point takes what several pages accumulated."
  (let ((posts (my-forge-ediff-review-model-parse-conversation-nodes
                '(((body . "one") (author (login . "alice")))
                  ((body . "two") (author (login . "bob")))))))
    (should (equal '("one" "two") (mapcar (lambda (p) (plist-get p :body))
                                          posts)))))

(ert-deftest review-model-should-parse-accumulated-thread-nodes ()
  (let ((entries (my-forge-ediff-review-model-parse-review-thread-nodes
                  (list (my-forge-ediff-review-model-test--thread
                         nil '((path . "a.el") (line . 3) (diffSide . "RIGHT"))
                         (list (my-forge-ediff-review-model-test--comment
                                "body" "alice")))))))
    (should (= 1 (length entries)))
    (should (equal "a.el" (plist-get (car entries) :path)))))

;;;; Browser URLs

(ert-deftest review-model-web-host-should-strip-the-api-prefix ()
  (should (equal "github.com"
                 (my-forge-ediff-review-model-web-host "api.github.com"))))

(ert-deftest review-model-web-host-should-strip-an-api-path ()
  (should (equal "ghe.example.com"
                 (my-forge-ediff-review-model-web-host
                  "ghe.example.com/api/v3"))))

(ert-deftest review-model-web-host-should-default-without-a-host ()
  "A nil apihost means ghub's default, which is github.com."
  (should (equal "github.com" (my-forge-ediff-review-model-web-host nil)))
  (should (equal "github.com" (my-forge-ediff-review-model-web-host ""))))

(ert-deftest review-model-web-host-should-leave-a-plain-host-alone ()
  (should (equal "ghe.example.com"
                 (my-forge-ediff-review-model-web-host "ghe.example.com"))))

(ert-deftest review-model-pullreq-url-should-point-at-the-pr ()
  (should (equal "https://github.com/garaemon/emacs.d/pull/42"
                 (my-forge-ediff-review-model-pullreq-url
                  "api.github.com" "garaemon" "emacs.d" 42))))

(ert-deftest review-model-pullreq-url-should-work-on-enterprise ()
  (should (equal "https://ghe.example.com/org/repo/pull/7"
                 (my-forge-ediff-review-model-pullreq-url
                  "ghe.example.com/api/v3" "org" "repo" 7))))

(ert-deftest review-model-thread-entries-should-carry-a-url ()
  (let ((entries (my-forge-ediff-review-model-parse-review-threads
                  (my-forge-ediff-review-model-test--threads-response
                   (list (my-forge-ediff-review-model-test--thread
                          nil '((path . "a.el") (line . 12) (diffSide . "RIGHT"))
                          '(((body . "hi") (author (login . "alice"))
                             (url . "https://github.com/o/r/pull/1#r1")))))))))
    (should (equal "https://github.com/o/r/pull/1#r1"
                   (plist-get (car entries) :url)))))

;;;; API host resolution (github.com and GitHub Enterprise)

(ert-deftest review-model-resolve-host-should-return-github-apihost ()
  (should (equal "api.github.com"
                 (my-forge-ediff-review-model-resolve-host "api.github.com"))))

(ert-deftest review-model-resolve-host-should-return-enterprise-apihost ()
  (should (equal "ghe.example.com/api/v3"
                 (my-forge-ediff-review-model-resolve-host
                  "ghe.example.com/api/v3"))))

(ert-deftest review-model-resolve-host-should-return-nil-when-nil ()
  (should-not (my-forge-ediff-review-model-resolve-host nil)))

(ert-deftest review-model-resolve-host-should-return-nil-when-empty ()
  (should-not (my-forge-ediff-review-model-resolve-host "")))

;;;; Conversation comments (GitHub GraphQL response)

(defun my-forge-ediff-review-model-test--conversation-response
    (comment-nodes &optional node-id)
  "Wrap COMMENT-NODES and NODE-ID in the pullRequest GraphQL envelope."
  `((data
     (repository
      (pullRequest
       ,@(when node-id `((id . ,node-id)))
       (comments
        (nodes . ,comment-nodes)))))))

(defun my-forge-ediff-review-model-test--post (body author &optional created-at)
  "Build one conversation comment node from BODY, AUTHOR login, CREATED-AT."
  `((id . "IC_1")
    (body . ,body)
    ,@(when created-at `((createdAt . ,created-at)))
    (url . "https://github.com/o/r/pull/1#issuecomment-1")
    (author (login . ,author))))

(ert-deftest review-model-conversation-should-parse-comments-in-order ()
  (let ((posts (my-forge-ediff-review-model-parse-conversation
                (my-forge-ediff-review-model-test--conversation-response
                 (list (my-forge-ediff-review-model-test--post
                        "first" "alice" "2026-01-15T10:30:00Z")
                       (my-forge-ediff-review-model-test--post
                        "second" "bob"))))))
    (should (= 2 (length posts)))
    (should (equal "first" (plist-get (car posts) :body)))
    (should (equal "alice" (plist-get (car posts) :author)))
    (should (equal "2026-01-15T10:30:00Z"
                   (plist-get (car posts) :created-at)))
    (should (equal "second" (plist-get (cadr posts) :body)))
    (should (equal "bob" (plist-get (cadr posts) :author)))))

(ert-deftest review-model-conversation-should-name-deleted-author-unknown ()
  "A comment whose author was deleted has no `author' object at all."
  (let ((posts (my-forge-ediff-review-model-parse-conversation
                (my-forge-ediff-review-model-test--conversation-response
                 '(((id . "IC_1") (body . "orphan")))))))
    (should (equal "unknown" (plist-get (car posts) :author)))))

(ert-deftest review-model-conversation-should-accept-vector-nodes ()
  "Some JSON readers hand back vectors rather than lists."
  (let ((posts (my-forge-ediff-review-model-parse-conversation
                (my-forge-ediff-review-model-test--conversation-response
                 (vector (my-forge-ediff-review-model-test--post
                          "vectored" "alice"))))))
    (should (= 1 (length posts)))
    (should (equal "vectored" (plist-get (car posts) :body)))))

(ert-deftest review-model-conversation-should-return-empty-for-no-comments ()
  (should-not (my-forge-ediff-review-model-parse-conversation
               (my-forge-ediff-review-model-test--conversation-response nil))))

(ert-deftest review-model-conversation-should-parse-pr-node-id ()
  (should (equal "PR_kwABC"
                 (my-forge-ediff-review-model-parse-pr-node-id
                  (my-forge-ediff-review-model-test--conversation-response
                   nil "PR_kwABC")))))

(ert-deftest review-model-conversation-node-id-should-be-nil-when-absent ()
  (should-not (my-forge-ediff-review-model-parse-pr-node-id
               (my-forge-ediff-review-model-test--conversation-response nil))))

;;;; Conversation formatting

(ert-deftest review-model-format-conversation-should-follow-the-description ()
  "The PR body is rendered first, then the comments beneath it."
  (let* ((process-environment (cons "TZ=UTC" process-environment))
         (text (my-forge-ediff-review-model-format-conversation
                7 "Title" "Body."
                (list (list :author "alice" :body "Looks good."
                            :created-at "2026-01-15T10:30:00Z")))))
    (should (string-prefix-p "# PR #7: Title\n\nBody.\n" text))
    (should (string-match-p "^## Conversation (1)$" text))
    (should (string-match-p "^### alice — 2026-01-15 10:30$" text))
    (should (string-match-p "^Looks good\\.$" text))))

(ert-deftest review-model-format-conversation-should-keep-comment-order ()
  (let ((text (my-forge-ediff-review-model-format-conversation
               7 "Title" "Body."
               (list (list :author "alice" :body "first")
                     (list :author "bob" :body "second")))))
    (should (< (string-match "### alice" text)
               (string-match "### bob" text)))))

(ert-deftest review-model-format-conversation-should-say-when-empty ()
  (let ((text (my-forge-ediff-review-model-format-conversation
               7 "Title" "Body." nil)))
    (should (string-match-p "Nothing posted yet\\." text))
    (should-not (string-match-p "###" text))))

(ert-deftest review-model-format-conversation-should-not-wrap-bodies ()
  "Bodies stay verbatim so markdown code blocks and lists survive."
  (let* ((body (concat "Try this:\n\n```elisp\n(message \"hi\")\n```\n\n"
                       "- one\n- two"))
         (text (my-forge-ediff-review-model-format-conversation
                7 "Title" "Body."
                (list (list :author "alice" :body body)))))
    (should (string-match-p "(message \"hi\")" text))
    (should (string-match-p "^- one$" text))))

(ert-deftest review-model-format-conversation-should-mark-an-empty-body ()
  (let ((text (my-forge-ediff-review-model-format-conversation
               7 "Title" "Body."
               (list (list :author "alice" :body "   ")))))
    (should (string-match-p "(empty comment)" text))))

(ert-deftest review-model-format-conversation-should-omit-a-missing-time ()
  "A comment with no timestamp gets a byline without a trailing dash."
  (let ((text (my-forge-ediff-review-model-format-conversation
               7 "Title" "Body."
               (list (list :author "alice" :body "hi")))))
    (should (string-match-p "^### alice$" text))))

(provide 'my-forge-ediff-review-model-test)
;;; my-forge-ediff-review-model-test.el ends here
