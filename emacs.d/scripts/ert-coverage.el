;;; ert-coverage.el --- Measure the coverage of the ERT tests -*- lexical-binding: t; -*-

;;; Commentary:
;; Runs every ERT test under undercover and writes the line coverage as LCOV,
;; which scripts/coverage_report.py at the repository root reads.  Run from
;; emacs.d:
;;
;;   emacs -Q --batch -l scripts/ert-coverage.el -f ert-coverage-run ert.lcov
;;
;; The first run installs the packages that the tests need into
;; .cache/ert-coverage-elpa, apart from the packages of the interactive Emacs.

;;; Code:

(require 'package)

(defvar undercover-force-coverage)

(defconst ert-coverage-directory
  (expand-file-name "../" (file-name-directory (or load-file-name buffer-file-name)))
  "The emacs.d directory of this checkout.")

(defconst ert-coverage-packages '(magit ghub projectile undercover)
  "Packages that the tests and the measurement need.")

;; Mocking a primitive makes Emacs compile a native trampoline, which fails
;; without a working libgccjit, such as in Emacs.app on macOS.
(setq native-comp-enable-subr-trampolines nil)

(defun ert-coverage-install-packages ()
  "Install the missing packages of `ert-coverage-packages' and activate all."
  (setq package-user-dir
        (expand-file-name ".cache/ert-coverage-elpa" ert-coverage-directory))
  (add-to-list 'package-archives '("melpa" . "https://melpa.org/packages/") t)
  (add-to-list 'package-archives
               '("nongnu" . "https://elpa.nongnu.org/nongnu/") t)
  (package-initialize)
  (unless (seq-every-p #'package-installed-p ert-coverage-packages)
    (package-refresh-contents)
    (dolist (package ert-coverage-packages)
      (unless (package-installed-p package)
        (package-install package)))))

(defun ert-coverage-instrument (source-files lcov-file)
  "Measure SOURCE-FILES once loaded, and write LCOV-FILE when Emacs exits.
undercover must be on the `load-path'."
  (require 'undercover)
  (setq undercover-force-coverage t)
  ;; undercover lowers the counts between two stop points to the count of the
  ;; first.  Edebug passes index 0 as a placeholder for a plain variable, so an
  ;; `interactive' form that never runs would zero its whole function.
  (defalias 'undercover--align-counts-between-stop-points #'ignore)
  (eval `(undercover (:files ,@source-files)
                     (:report-format 'lcov)
                     (:report-file ,(expand-file-name lcov-file))
                     (:merge-report nil)
                     (:send-report nil))
        t))

(defun ert-coverage-list-elisp-files (subdirectory)
  "Return the absolute paths of the .el files in SUBDIRECTORY of emacs.d."
  (directory-files (expand-file-name subdirectory ert-coverage-directory)
                   t "\\`[^.].*\\.el\\'"))

(defun ert-coverage-run ()
  "Run every ERT test, write the LCOV file named on the command line, and exit.
The exit status is nonzero when a test fails."
  (let ((lcov-file (or (pop command-line-args-left)
                       (error "Usage: -f ert-coverage-run LCOV-FILE")))
        (source-directories '("lisp" "benchmarks")))
    (ert-coverage-install-packages)
    (ert-coverage-instrument
     (mapcan #'ert-coverage-list-elisp-files source-directories) lcov-file)
    (dolist (directory source-directories)
      (add-to-list 'load-path (expand-file-name directory ert-coverage-directory)))
    (dolist (test-file (ert-coverage-list-elisp-files "tests"))
      (load test-file nil t))
    (ert-run-tests-batch-and-exit)))

(provide 'ert-coverage)
;;; ert-coverage.el ends here
