;;; my-magit-side-by-side-test.el --- Tests for the side-by-side revision diff -*- lexical-binding: t; -*-

;;; Commentary:
;; Integration tests that show a real commit in a Magit revision buffer.
;;
;; 1. With `my-magit-side-by-side-mode' on, a replaced line shows its old
;;    and new text on the same screen line.
;; 2. With the mode off, Magit keeps its stacked diff.
;; 3. RET on a row visits the new file at the line of the row.
;; 4. A change of the window width redraws the rows, and only then.
;;
;; The tests are skipped when Magit is not installed.  Run with:
;;
;;   emacs -Q --batch --eval "(package-initialize)" \
;;     -L lisp -l ert -l tests/my-magit-side-by-side-test.el \
;;     -f ert-run-tests-batch-and-exit

;;; Code:

(require 'ert)
(require 'cl-lib)

(defvar my-magit-side-by-side-test--available
  (and (require 'magit nil t)
       (progn
         (add-to-list 'load-path
                      (expand-file-name
                       "../lisp"
                       (file-name-directory (or load-file-name buffer-file-name))))
         (require 'my-magit-side-by-side nil t)))
  "Non-nil when Magit and the module under test are loadable.")

(defun my-magit-side-by-side-test--run-git (directory &rest args)
  "Run git with ARGS inside DIRECTORY, signalling on failure."
  (let ((default-directory (file-name-as-directory directory)))
    (unless (zerop (apply #'call-process "git" nil nil nil args))
      (error "git %S failed in %s" args directory))))

(defun my-magit-side-by-side-test--commit-lines (directory message &rest lines)
  "Commit LINES as the content of file.txt in DIRECTORY with MESSAGE."
  (with-temp-file (expand-file-name "file.txt" directory)
    (dolist (line lines) (insert line "\n")))
  (my-magit-side-by-side-test--run-git directory "add" "file.txt")
  (my-magit-side-by-side-test--run-git directory "commit" "-qm" message))

(defun my-magit-side-by-side-test--make-repo ()
  "Return a temporary repository whose last commit replaces \"old line\"."
  (let ((directory (make-temp-file "my-magit-side-by-side-test" t)))
    (my-magit-side-by-side-test--run-git directory "init" "-q")
    (my-magit-side-by-side-test--run-git directory "config" "user.email" "t@example.com")
    (my-magit-side-by-side-test--run-git directory "config" "user.name" "Test")
    (my-magit-side-by-side-test--commit-lines directory "base" "first" "old line" "last")
    (my-magit-side-by-side-test--commit-lines directory "head" "first" "new line" "last")
    directory))

(defmacro my-magit-side-by-side-test--with-revision (enabled &rest body)
  "Run BODY in a revision buffer of a fresh commit.
The side-by-side mode is on when ENABLED is non-nil."
  (declare (indent 1))
  `(let ((directory (my-magit-side-by-side-test--make-repo))
         (was-enabled my-magit-side-by-side-mode))
     (unwind-protect
         (save-window-excursion
           (my-magit-side-by-side-mode (if ,enabled 1 -1))
           (let ((default-directory (file-name-as-directory directory)))
             (magit-show-commit "HEAD")
             (with-current-buffer (magit-get-mode-buffer 'magit-revision-mode)
               ,@body)))
       (my-magit-side-by-side-mode (if was-enabled 1 -1))
       (dolist (buffer (buffer-list))
         (when (string-prefix-p (file-name-as-directory directory)
                                (or (buffer-local-value 'default-directory buffer) ""))
           (kill-buffer buffer)))
       (delete-directory directory t))))

(ert-deftest my-magit-side-by-side-should-put-both-versions-on-one-line ()
  (skip-unless my-magit-side-by-side-test--available)
  (my-magit-side-by-side-test--with-revision t
    (goto-char (point-min))
    (should (re-search-forward "old line.*new line" nil t))))

(ert-deftest my-magit-side-by-side-should-keep-the-stacked-diff-when-off ()
  (skip-unless my-magit-side-by-side-test--available)
  (my-magit-side-by-side-test--with-revision nil
    (goto-char (point-min))
    (should (re-search-forward "^-old line$" nil t))))

(ert-deftest my-magit-side-by-side-should-visit-the-new-line ()
  (skip-unless my-magit-side-by-side-test--available)
  (my-magit-side-by-side-test--with-revision t
    (goto-char (point-min))
    (re-search-forward "old line")
    (my-magit-side-by-side-visit-file)
    (should (equal (list (file-name-nondirectory buffer-file-name)
                         (line-number-at-pos))
                   '("file.txt" 2)))))

;;; Redrawing after the window width changes.

(defmacro my-magit-side-by-side-test--counting-refreshes (&rest body)
  "Run BODY and return how many times it refreshed a Magit buffer."
  (declare (indent 0))
  `(let ((refresh-count 0))
     (cl-letf (((symbol-function 'magit-refresh-buffer)
                (lambda (&rest _) (cl-incf refresh-count))))
       ,@body)
     refresh-count))

(ert-deftest my-magit-side-by-side-should-watch-the-window-size-after-drawing ()
  (skip-unless my-magit-side-by-side-test--available)
  (my-magit-side-by-side-test--with-revision t
    (should (memq #'my-magit-side-by-side--schedule-redraw
                  (buffer-local-value 'window-size-change-functions
                                      (current-buffer))))))

(ert-deftest my-magit-side-by-side-should-redraw-for-a-new-width ()
  (skip-unless my-magit-side-by-side-test--available)
  (my-magit-side-by-side-test--with-revision t
    (setq my-magit-side-by-side--drawn-width 1)
    (should (= (my-magit-side-by-side-test--counting-refreshes
                 (my-magit-side-by-side--redraw-if-resized (current-buffer)))
               1))))

(ert-deftest my-magit-side-by-side-should-not-redraw-for-the-same-width ()
  (skip-unless my-magit-side-by-side-test--available)
  (my-magit-side-by-side-test--with-revision t
    (should (= (my-magit-side-by-side-test--counting-refreshes
                 (my-magit-side-by-side--redraw-if-resized (current-buffer)))
               0))))

(ert-deftest my-magit-side-by-side-should-not-redraw-when-the-mode-is-off ()
  (skip-unless my-magit-side-by-side-test--available)
  (my-magit-side-by-side-test--with-revision t
    (setq my-magit-side-by-side--drawn-width 1)
    (should (= (my-magit-side-by-side-test--counting-refreshes
                 (let ((my-magit-side-by-side-mode nil))
                   (my-magit-side-by-side--redraw-if-resized (current-buffer))))
               0))))

(provide 'my-magit-side-by-side-test)
;;; my-magit-side-by-side-test.el ends here
