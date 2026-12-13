;;; my-forge-ediff-review-test.el --- Editor/store regression tests -*- lexical-binding: t; -*-

;;; Commentary:
;; Tests for the comment/memo editor backing logic in
;; `my-forge-ediff-review' (`--store-entry' and `--existing-entry-body').
;; Comments and memos behave the same way: a line carries at most one
;; entry of each kind, reopening prefills the existing body for in-place
;; editing, and saving empty removes it.
;;
;; Loading `my-forge-ediff-review' pulls in ghub/magit, so the tests are
;; skipped when that stack is unavailable.  Run with:
;;
;;   emacs -Q --batch --eval "(package-initialize)" \
;;     -L lisp -l ert -l tests/my-forge-ediff-review-test.el \
;;     -f ert-run-tests-batch-and-exit

;;; Code:

(require 'ert)
(require 'cl-lib)

(defvar my-forge-ediff-review-test--available
  (and (require 'magit nil t)
       (require 'ediff nil t)
       (progn
         (add-to-list 'load-path
                      (expand-file-name
                       "../lisp"
                       (file-name-directory (or load-file-name buffer-file-name))))
         (require 'my-forge-ediff-review nil t))
       t)
  "Non-nil when the magit/ghub stack needed by these tests is loadable.")

(defconst my-forge-ediff-review-test--ctx '(:path "a.el" :line 10 :side "RIGHT")
  "A sample line context shared by the tests.")

(defmacro my-forge-ediff-review-test--with-session (initial &rest body)
  "Run BODY with `my-forge-ediff-review--session' bound to INITIAL."
  (declare (indent 1))
  `(let ((my-forge-ediff-review--session ,initial))
     ,@body))

(ert-deftest my-forge-ediff-review-replaces-existing-comment-on-same-line ()
  "Re-saving a comment on the same line replaces it instead of appending."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-session (list :comments nil :memos nil)
                                            (my-forge-ediff-review--store-entry
                                             my-forge-ediff-review-test--ctx 'comment "first")
                                            (my-forge-ediff-review--store-entry
                                             my-forge-ediff-review-test--ctx 'comment "second")
                                            (let ((comments (plist-get my-forge-ediff-review--session :comments)))
                                              (should (= 1 (length comments)))
                                              (should (equal "second" (plist-get (car comments) :body))))))

(ert-deftest my-forge-ediff-review-keeps-comments-on-different-lines ()
  "Comments on distinct lines coexist."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-session (list :comments nil :memos nil)
                                            (my-forge-ediff-review--store-entry
                                             '(:path "a.el" :line 10 :side "RIGHT") 'comment "ten")
                                            (my-forge-ediff-review--store-entry
                                             '(:path "a.el" :line 20 :side "RIGHT") 'comment "twenty")
                                            (should (= 2 (length (plist-get my-forge-ediff-review--session :comments))))))

(ert-deftest my-forge-ediff-review-removes-comment-saved-empty ()
  "Saving an empty body removes the existing comment on that line."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-session
   (list :comments (list (append my-forge-ediff-review-test--ctx
                                 (list :body "old")))
         :memos nil)
   (my-forge-ediff-review--store-entry
    my-forge-ediff-review-test--ctx 'comment "")
   (should (null (plist-get my-forge-ediff-review--session :comments)))))

(ert-deftest my-forge-ediff-review-prefills-existing-comment-body ()
  "Reopening the editor on a commented line returns its body for prefill."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-session
   (list :comments (list (append my-forge-ediff-review-test--ctx
                                 (list :body "draft")))
         :memos nil)
   (should (equal "draft"
                  (my-forge-ediff-review--existing-entry-body
                   my-forge-ediff-review-test--ctx 'comment)))))

(ert-deftest my-forge-ediff-review-still-replaces-existing-memo ()
  "Memo behaviour is unchanged: one editable memo per line."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-session (list :comments nil :memos nil)
                                            (my-forge-ediff-review--store-entry
                                             my-forge-ediff-review-test--ctx 'memo "m1")
                                            (my-forge-ediff-review--store-entry
                                             my-forge-ediff-review-test--ctx 'memo "m2")
                                            (let ((memos (plist-get my-forge-ediff-review--session :memos)))
                                              (should (= 1 (length memos)))
                                              (should (equal "m2" (plist-get (car memos) :body))))))

(ert-deftest my-forge-ediff-review-dims-diff-faces-when-session-active ()
  "Softening remaps every diff face to a background-only spec locally."
  (skip-unless my-forge-ediff-review-test--available)
  (with-temp-buffer
    (my-forge-ediff-review-test--with-session (list :comments nil :memos nil)
                                              (let ((my-forge-ediff-review-dim-diff-faces t))
                                                (my-forge-ediff-review--dim-diff-faces)
                                                (should (local-variable-p 'face-remapping-alist))
                                                (dolist (pair my-forge-ediff-review--dim-diff-faces)
                                                  ;; The face is remapped and the remap only touches the
                                                  ;; background, leaving the font-lock foreground intact.
                                                  (should (assq (car pair) face-remapping-alist))
                                                  (should (plist-get (cdr pair) :background))
                                                  (should-not (plist-get (cdr pair) :foreground)))))))

(ert-deftest my-forge-ediff-review-does-not-dim-when-disabled ()
  "No remap happens when softening is turned off."
  (skip-unless my-forge-ediff-review-test--available)
  (with-temp-buffer
    (my-forge-ediff-review-test--with-session (list :comments nil :memos nil)
                                              (let ((my-forge-ediff-review-dim-diff-faces nil))
                                                (my-forge-ediff-review--dim-diff-faces)
                                                (should-not (assq 'ediff-current-diff-A face-remapping-alist))))))

(ert-deftest my-forge-ediff-review-does-not-dim-without-session ()
  "No remap happens outside an active review session."
  (skip-unless my-forge-ediff-review-test--available)
  (with-temp-buffer
    (my-forge-ediff-review-test--with-session nil
                                              (let ((my-forge-ediff-review-dim-diff-faces t))
                                                (my-forge-ediff-review--dim-diff-faces)
                                                (should-not (assq 'ediff-current-diff-A face-remapping-alist))))))

;;;; Conversation buffer

(defmacro my-forge-ediff-review-test--with-conversation (session &rest body)
  "Run BODY with SESSION active and the conversation buffer killed after.
The buffer is global and named, so leaving it behind would leak its mode
and point into the next test."
  (declare (indent 1))
  `(let ((my-forge-ediff-review--session ,session))
     (unwind-protect
         (progn ,@body)
       (let ((buf (get-buffer
                   my-forge-ediff-review--conversation-buffer-name)))
         (when (buffer-live-p buf)
           (kill-buffer buf))))))

(defun my-forge-ediff-review-test--conversation-session (&optional comments)
  "Return a minimal session plist carrying COMMENTS as the conversation."
  (list :num 42 :title "A title" :body "A body."
        :conversation comments :pr-node-id nil))

(ert-deftest my-forge-ediff-review-conversation-renders-description-and-comments ()
  "The buffer shows the PR body first, then each comment."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-conversation
      (my-forge-ediff-review-test--conversation-session
       (list (list :author "alice" :body "Looks good.")))
    (with-current-buffer (my-forge-ediff-review--render-conversation)
      (should (string-prefix-p "# PR #42: A title" (buffer-string)))
      (should (string-match-p "### alice" (buffer-string)))
      (should (string-match-p "Looks good\\." (buffer-string))))))

(ert-deftest my-forge-ediff-review-conversation-buffer-is-read-only ()
  "The buffer must not be editable, and `g'/`q' must reach our commands."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-conversation
      (my-forge-ediff-review-test--conversation-session)
    (with-current-buffer (my-forge-ediff-review--render-conversation)
      (should buffer-read-only)
      (should (eq (key-binding (kbd "g"))
                  #'my-forge-ediff-review-show-conversation))
      (should (eq (key-binding (kbd "q")) #'quit-window)))))

(ert-deftest my-forge-ediff-review-conversation-refresh-keeps-point ()
  "A background refresh must not yank the reader back to the top."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-conversation
      (my-forge-ediff-review-test--conversation-session
       (list (list :author "alice" :body "Looks good.")))
    (with-current-buffer (my-forge-ediff-review--render-conversation)
      (goto-char (point-max))
      (let ((before (point)))
        (my-forge-ediff-review--render-conversation)
        (should (= before (point)))))))

(ert-deftest my-forge-ediff-review-conversation-stores-fetched-comments ()
  "A response for the session's own PR replaces the seed and keeps the id."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-conversation
      (my-forge-ediff-review-test--conversation-session
       (list (list :author "seed" :body "from forge")))
    (my-forge-ediff-review--on-conversation-fetched
     '(((body . "from api") (author (login . "bob"))))
     '((data (repository (pullRequest (id . "PR_kwABC")))))
     42)
    (let ((posts (plist-get my-forge-ediff-review--session :conversation)))
      (should (= 1 (length posts)))
      (should (equal "from api" (plist-get (car posts) :body))))
    (should (equal "PR_kwABC"
                   (plist-get my-forge-ediff-review--session :pr-node-id)))))

(ert-deftest my-forge-ediff-review-conversation-ignores-other-pr-response ()
  "A reply that outlives its session must not land under another PR."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-conversation
      (my-forge-ediff-review-test--conversation-session
       (list (list :author "seed" :body "from forge")))
    (my-forge-ediff-review--on-conversation-fetched
     '(((body . "wrong PR") (author (login . "eve"))))
     '((data (repository (pullRequest (id . "PR_other")))))
     99)
    (should (equal "from forge"
                   (plist-get
                    (car (plist-get my-forge-ediff-review--session
                                    :conversation))
                    :body)))
    (should-not (plist-get my-forge-ediff-review--session :pr-node-id))))

;;;; Paged GraphQL requests

(defun my-forge-ediff-review-test--page (nodes &optional cursor)
  "Build one comments page carrying NODES, continuing when CURSOR is given."
  `((data
     (repository
      (pullRequest
       (comments
        (pageInfo (hasNextPage . ,(if cursor t :json-false))
                  (endCursor . ,cursor))
        (nodes . ,nodes)))))))

(defmacro my-forge-ediff-review-test--with-ghub-pages (pages asked &rest body)
  "Run BODY with `ghub-query' replaced by one serving PAGES in order.
Each request's `after' variable is pushed onto ASKED, so a test can
assert the cursor was actually threaded through rather than the pages
merely being concatenated."
  (declare (indent 2))
  `(cl-letf (((symbol-function 'ghub-query)
              (lambda (_query variables &rest args)
                (push (alist-get 'after variables) ,asked)
                (funcall (plist-get args :callback) (pop ,pages)))))
     ,@body))

(ert-deftest my-forge-ediff-review-pagination-follows-the-cursor ()
  "Every page is fetched and the nodes arrive as one list."
  (skip-unless my-forge-ediff-review-test--available)
  (let ((pages (list (my-forge-ediff-review-test--page
                      '(((body . "one"))) "C1")
                     (my-forge-ediff-review-test--page
                      '(((body . "two"))))))
        (asked nil)
        (got 'unset))
    (my-forge-ediff-review-test--with-ghub-pages pages asked
      (let ((my-forge-ediff-review--session (list :host nil)))
        (my-forge-ediff-review--query-all-pages
         "query" '((owner . "o"))
         '(repository pullRequest comments)
         (lambda (nodes _response) (setq got nodes)))))
    (should (equal '(((body . "one")) ((body . "two"))) got))
    ;; First request carries no cursor; the second carries the first page's.
    (should (equal '(nil "C1") (nreverse asked)))))

(ert-deftest my-forge-ediff-review-pagination-stops-on-a-single-page ()
  (skip-unless my-forge-ediff-review-test--available)
  (let ((pages (list (my-forge-ediff-review-test--page '(((body . "only"))))))
        (asked nil)
        (calls 0))
    (my-forge-ediff-review-test--with-ghub-pages pages asked
      (let ((my-forge-ediff-review--session (list :host nil)))
        (my-forge-ediff-review--query-all-pages
         "query" '((owner . "o"))
         '(repository pullRequest comments)
         (lambda (_nodes _response) (setq calls (1+ calls))))))
    (should (= 1 calls))
    (should (equal '(nil) asked))))

(ert-deftest my-forge-ediff-review-threads-ignore-other-pr-response ()
  "The threads fetch guards on PR number the way the conversation does."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-session
      (list :num 42 :existing 'untouched)
    (my-forge-ediff-review--on-threads-fetched nil 99)
    (should (eq 'untouched
                (plist-get my-forge-ediff-review--session :existing)))))

;;;; Outdated thread overlays

(defun my-forge-ediff-review-test--card-at (line)
  "Return the review overlay card rendered after LINE, or nil."
  (save-excursion
    (goto-char (point-min))
    (forward-line (1- line))
    (car (delq nil
               (mapcar (lambda (overlay)
                         (and (overlay-get overlay 'my-forge-ediff-review)
                              (overlay-get overlay 'after-string)))
                       (overlays-in (line-end-position)
                                    (line-end-position)))))))

(defmacro my-forge-ediff-review-test--with-overlaid-thread (thread &rest body)
  "Run BODY in a 20-line revision buffer overlaid with existing THREAD."
  (declare (indent 1))
  `(with-temp-buffer
     (insert (mapconcat #'number-to-string (number-sequence 1 20) "\n"))
     (setq-local my-magit-ediff--buf-file "a.el")
     (setq-local my-magit-ediff--buf-rev "head")
     (let ((my-forge-ediff-review--session
            (list :base-rev "base" :head-rev "head"
                  :comments nil :memos nil :existing (list ,thread))))
       (my-forge-ediff-review--reapply-overlays)
       ,@body)))

(ert-deftest my-forge-ediff-review-marks-an-outdated-thread ()
  "The header says so and the card is painted with the outdated face."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-overlaid-thread
      (list :path "a.el" :line 3 :side "RIGHT" :body "stale"
            :author "alice" :outdated t :thread-id "T1")
    (let ((card (my-forge-ediff-review-test--card-at 3)))
      (should card)
      (should (string-match-p "(outdated)" card))
      (should (eq 'my-forge-ediff-review-outdated-comment-face
                  (get-text-property 1 'face card))))))

(ert-deftest my-forge-ediff-review-leaves-a-current-thread-unmarked ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-overlaid-thread
      (list :path "a.el" :line 3 :side "RIGHT" :body "current"
            :author "alice" :outdated nil :thread-id "T1")
    (let ((card (my-forge-ediff-review-test--card-at 3)))
      (should card)
      (should-not (string-match-p "(outdated)" card))
      (should (eq 'my-forge-ediff-review-existing-comment-face
                  (get-text-property 1 'face card))))))

;;;; Opening at GitHub

(defmacro my-forge-ediff-review-test--capture-browse (place &rest body)
  "Run BODY with `browse-url' recording its argument into PLACE."
  (declare (indent 1))
  `(cl-letf (((symbol-function 'browse-url)
              (lambda (url &rest _) (setq ,place url))))
     ,@body))

(ert-deftest my-forge-ediff-review-opens-the-thread-under-point ()
  "A line carrying a posted thread opens that comment, not the PR page."
  (skip-unless my-forge-ediff-review-test--available)
  (let ((opened nil))
    (my-forge-ediff-review-test--with-overlaid-thread
        (list :path "a.el" :line 3 :side "RIGHT" :body "hi" :author "alice"
              :thread-id "T1" :url "https://github.com/o/r/pull/1#r1")
      (goto-char (point-min))
      (forward-line 2)
      (my-forge-ediff-review-test--capture-browse opened
        (my-forge-ediff-review-open-at-github)))
    (should (equal "https://github.com/o/r/pull/1#r1" opened))))

(ert-deftest my-forge-ediff-review-falls-back-to-the-pr-page ()
  "A line with no thread on it opens the pull request itself."
  (skip-unless my-forge-ediff-review-test--available)
  (let ((opened nil))
    (my-forge-ediff-review-test--with-overlaid-thread
        (list :path "a.el" :line 3 :side "RIGHT" :body "hi" :author "alice"
              :thread-id "T1" :url "https://github.com/o/r/pull/1#r1")
      (setf (plist-get my-forge-ediff-review--session :owner) "garaemon")
      (setf (plist-get my-forge-ediff-review--session :repo) "emacs.d")
      (setf (plist-get my-forge-ediff-review--session :num) 42)
      (goto-char (point-min))
      (my-forge-ediff-review-test--capture-browse opened
        (my-forge-ediff-review-open-at-github)))
    (should (equal "https://github.com/garaemon/emacs.d/pull/42" opened))))

;;;; GraphQL schema fields

;; GitHub rejects the whole query when one field is unknown, so a wrong
;; reaction field name silently drops every thread and comment.
(ert-deftest my-forge-ediff-review-queries-should-count-reactors ()
  (should (cl-every
           (lambda (query)
             (and (string-match-p "reactors *{ *totalCount *}" query)
                  (not (string-match-p "reactions *{" query))))
           (list my-forge-ediff-review--conversation-query
                 my-forge-ediff-review--reviews-query
                 my-forge-ediff-review--threads-query))))

;;;; Annotated-line navigation

(defmacro my-forge-ediff-review-test--in-revision-buffer (session &rest body)
  "Run BODY in a 20-line revision buffer with SESSION active.
The buffer carries the file/rev locals that `--current-context' reads,
so navigation resolves a path and side the way it does during a review."
  (declare (indent 1))
  `(with-temp-buffer
     (insert (mapconcat #'number-to-string (number-sequence 1 20) "\n"))
     (setq-local my-magit-ediff--buf-file "a.el")
     (setq-local my-magit-ediff--buf-rev "head")
     (let ((my-forge-ediff-review--session ,session))
       ,@body)))

(defun my-forge-ediff-review-test--nav-session ()
  "Return a session annotating a.el at lines 5 (twice) and 12."
  (list :base-rev "base" :head-rev "head"
        :existing (list (list :path "a.el" :line 5 :side "RIGHT"
                              :thread-id "T1" :body "x"))
        :comments (list (list :path "a.el" :line 12 :side "RIGHT" :body "c"))
        :memos (list (list :path "a.el" :line 5 :side "RIGHT" :body "m"))))

(ert-deftest my-forge-ediff-review-next-annotation-walks-forward ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--in-revision-buffer
      (my-forge-ediff-review-test--nav-session)
    (goto-char (point-min))
    (my-forge-ediff-review-next-annotation)
    (should (= 5 (line-number-at-pos)))
    (my-forge-ediff-review-next-annotation)
    (should (= 12 (line-number-at-pos)))))

(ert-deftest my-forge-ediff-review-next-annotation-wraps-at-the-end ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--in-revision-buffer
      (my-forge-ediff-review-test--nav-session)
    (goto-char (point-max))
    (my-forge-ediff-review-next-annotation)
    (should (= 5 (line-number-at-pos)))))

(ert-deftest my-forge-ediff-review-prev-annotation-walks-backward ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--in-revision-buffer
      (my-forge-ediff-review-test--nav-session)
    (goto-char (point-min))
    (forward-line 14)
    (my-forge-ediff-review-prev-annotation)
    (should (= 12 (line-number-at-pos)))
    (my-forge-ediff-review-prev-annotation)
    (should (= 5 (line-number-at-pos)))))

(ert-deftest my-forge-ediff-review-annotation-visits-a-shared-line-once ()
  "A line carrying both a memo and a thread is one stop, not two."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--in-revision-buffer
      (my-forge-ediff-review-test--nav-session)
    (goto-char (point-min))
    (my-forge-ediff-review-next-annotation)
    (should (= 5 (line-number-at-pos)))
    (my-forge-ediff-review-next-annotation)
    (should (= 12 (line-number-at-pos)))))

(ert-deftest my-forge-ediff-review-annotation-errors-when-file-is-clean ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--in-revision-buffer
      (list :base-rev "base" :head-rev "head"
            :existing nil :comments nil :memos nil)
    (should-error (my-forge-ediff-review-next-annotation)
                  :type 'user-error)))

;;;; Sidebar rendering

(defmacro my-forge-ediff-review-test--with-sidebar (session files &rest body)
  "Run BODY with SESSION active, FILES as the engine file list, and cleanup.
The sidebar buffer is global and named, so it is killed afterwards."
  (declare (indent 2))
  `(let ((my-forge-ediff-review--session ,session)
         (my-magit-ediff--files ,files)
         (my-magit-ediff--current-index 0))
     (unwind-protect
         (progn ,@body)
       (let ((buf (get-buffer my-forge-ediff-review--sidebar-name)))
         (when (buffer-live-p buf)
           (kill-buffer buf))))))

(defun my-forge-ediff-review-test--sidebar-text ()
  "Render the sidebar and return its text."
  (my-forge-ediff-review--render-sidebar)
  (with-current-buffer my-forge-ediff-review--sidebar-name
    (buffer-string)))

(ert-deftest my-forge-ediff-review-sidebar-shows-unresolved-thread-counts ()
  "A file with discussion on GitHub advertises it before being opened."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-sidebar
      (list :num 42 :title "T" :reviewed nil :comments nil :memos nil
            :existing (list (list :path "a.el" :line 1 :side "RIGHT"
                                  :thread-id "T1" :resolved nil)
                            (list :path "a.el" :line 1 :side "RIGHT"
                                  :thread-id "T1" :resolved nil)
                            (list :path "a.el" :line 9 :side "RIGHT"
                                  :thread-id "T2" :resolved t)))
      '("a.el" "b.el")
    (let ((text (my-forge-ediff-review-test--sidebar-text)))
      ;; Two distinct threads, one of them still unresolved.
      (should (string-match-p "a\\.el \\[2t/1u\\]" text))
      ;; An untouched file stays quiet.
      (should (string-match-p "b\\.el$" (car (last (split-string text "\n" t))))))))

(ert-deftest my-forge-ediff-review-sidebar-counts-threads-not-replies ()
  "Ten replies on one thread must not read as ten things to look at."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-sidebar
      (list :num 42 :title "T" :reviewed nil :comments nil :memos nil
            :existing (mapcar (lambda (_)
                                (list :path "a.el" :line 1 :side "RIGHT"
                                      :thread-id "T1" :resolved nil))
                              (number-sequence 1 10)))
      '("a.el")
    (should (string-match-p "a\\.el \\[1t/1u\\]"
                            (my-forge-ediff-review-test--sidebar-text)))))

(ert-deftest my-forge-ediff-review-sidebar-combines-pending-and-existing ()
  "Own pending entries and GitHub threads appear in one suffix."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-sidebar
      (list :num 42 :title "T" :reviewed nil
            :comments (list (list :path "a.el" :line 3 :side "RIGHT" :body "c"))
            :memos (list (list :path "a.el" :line 4 :side "RIGHT" :body "m"))
            :existing (list (list :path "a.el" :line 1 :side "RIGHT"
                                  :thread-id "T1" :resolved t)))
      '("a.el")
    (should (string-match-p "a\\.el \\[1c/1m/1t\\]"
                            (my-forge-ediff-review-test--sidebar-text)))))

;;;; Sidebar diff stats

(ert-deftest my-forge-ediff-review-sidebar-shows-the-diffstat-of-each-file ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-sidebar
      (list :num 42 :title "T" :reviewed nil :comments nil :memos nil
            :existing nil
            :diffstat '(("a.el" :kind lines :added 12 :deleted 3)))
      '("a.el" "b.el")
    (let ((text (my-forge-ediff-review-test--sidebar-text)))
      (should (string-match-p "a\\.el \\+12 -3$" text)))))

(defmacro my-forge-ediff-review-test--pressing-spc-on (file &rest body)
  "Press SPC on the sidebar line of FILE, then run BODY in the sidebar."
  (declare (indent 1))
  `(my-forge-ediff-review-test--with-sidebar
       (list :num 42 :title "T" :reviewed nil :comments nil :memos nil
             :existing nil)
       '("a.el" "b.el")
     (my-forge-ediff-review--render-sidebar)
     (with-current-buffer my-forge-ediff-review--sidebar-name
       (goto-char (point-min))
       (search-forward ,file)
       (call-interactively (key-binding (kbd "SPC")))
       ,@body)))

(ert-deftest my-forge-ediff-review-sidebar-spc-should-toggle-reviewed ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--pressing-spc-on "b.el"
    (should (my-forge-ediff-review-model-reviewed-p
             (plist-get my-forge-ediff-review--session :reviewed) "b.el"))))

(ert-deftest my-forge-ediff-review-sidebar-spc-should-keep-point-on-the-file ()
  "Point stays put, the same as `d', rather than advancing like dired."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--pressing-spc-on "b.el"
    (should (equal "b.el" (my-forge-ediff-review--sidebar-file-at-point)))))

;;;; Conversation pane

(defun my-forge-ediff-review-test--close-side-windows ()
  "Delete every side window and kill the sidebar and conversation buffers."
  (dolist (window (window-list nil 'nomini))
    (when (window-parameter window 'window-side)
      (delete-window window)))
  (dolist (name (list my-forge-ediff-review--sidebar-name
                      my-forge-ediff-review--conversation-buffer-name))
    (when (get-buffer name)
      (kill-buffer name))))

(defmacro my-forge-ediff-review-test--with-pane (&rest body)
  "Run BODY in a fresh review session with the network fetches stubbed.
Side windows outlive a test, so they are torn down afterwards."
  (declare (indent 0))
  `(let ((my-forge-ediff-review--session
          (list :num 42 :title "T" :body "B" :reviewed nil
                :comments nil :memos nil :existing nil :conversation nil))
         (my-magit-ediff--files '("a.el"))
         (my-magit-ediff--current-index 0)
         (my-magit-ediff-navigation-function nil))
     (cl-letf (((symbol-function 'my-forge-ediff-review--fetch-conversation)
                #'ignore)
               ((symbol-function 'my-forge-ediff-review--fetch-reviews)
                #'ignore))
       (unwind-protect
           (progn (delete-other-windows) ,@body)
         (my-forge-ediff-review-test--close-side-windows)))))

(defun my-forge-ediff-review-test--pane-window ()
  "Return the window showing the conversation pane, or nil."
  (get-buffer-window my-forge-ediff-review--conversation-buffer-name))

(ert-deftest my-forge-ediff-review-pane-should-open-above-the-diff ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-pane
    (my-forge-ediff-review--show-conversation-pane)
    (should (eq 'top (window-parameter (my-forge-ediff-review-test--pane-window)
                                       'window-side)))))

(ert-deftest my-forge-ediff-review-pane-should-span-the-sidebar-too ()
  "Long description lines read better at the full frame width."
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-pane
    (my-forge-ediff-review--show-sidebar)
    (my-forge-ediff-review--show-conversation-pane)
    (should (= (frame-width)
               (window-total-width
                (my-forge-ediff-review-test--pane-window))))))

(ert-deftest my-forge-ediff-review-toggle-should-hide-a-visible-pane ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-pane
    (my-forge-ediff-review--show-conversation-pane)
    (my-forge-ediff-review-toggle-conversation)
    (should-not (my-forge-ediff-review-test--pane-window))))

(ert-deftest my-forge-ediff-review-toggle-should-show-a-hidden-pane ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-pane
    (my-forge-ediff-review-toggle-conversation)
    (should (my-forge-ediff-review-test--pane-window))))

(ert-deftest my-forge-ediff-review-start-should-show-the-pane-when-enabled ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-pane
    (let ((my-forge-ediff-review-conversation-pane-on-start t))
      (my-forge-ediff-review--show-conversation-on-start))
    (should (my-forge-ediff-review-test--pane-window))))

(ert-deftest my-forge-ediff-review-start-should-skip-the-pane-when-disabled ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-pane
    (let ((my-forge-ediff-review-conversation-pane-on-start nil))
      (my-forge-ediff-review--show-conversation-on-start))
    (should-not (my-forge-ediff-review-test--pane-window))))

(ert-deftest my-forge-ediff-review-cleanup-should-close-the-pane ()
  (skip-unless my-forge-ediff-review-test--available)
  (my-forge-ediff-review-test--with-pane
    (my-forge-ediff-review--show-conversation-pane)
    (my-forge-ediff-review--on-cleanup)
    (should-not (get-buffer my-forge-ediff-review--conversation-buffer-name))))

(ert-deftest my-forge-ediff-review-sidebar-d-should-toggle-the-pane ()
  (skip-unless my-forge-ediff-review-test--available)
  (should (eq (lookup-key my-forge-ediff-review-sidebar-mode-map (kbd "D"))
              #'my-forge-ediff-review-toggle-conversation)))

(provide 'my-forge-ediff-review-test)
;;; my-forge-ediff-review-test.el ends here
