;;; ert-coverage-test.el --- Tests for ert-coverage.el -*- lexical-binding: t; -*-

;;; Commentary:
;; The tests skip themselves unless undercover is installed, which
;; scripts/ert-coverage.el does.  Run them with the command in its commentary.

;;; Code:

(require 'ert)

(defconst ert-coverage-test-script
  (expand-file-name "../scripts/ert-coverage.el"
                    (file-name-directory (or load-file-name buffer-file-name)))
  "The script under test.")

(defconst ert-coverage-test-source
  "(defun sample-command (value)
  (interactive (list (and current-prefix-arg 1)))
  (let ((copy value))
    (+ copy 1)))\n"
  "A command whose `interactive' form never runs in a call from Lisp.")

(defun ert-coverage-test-measure-source (source)
  "Call `sample-command' of SOURCE in a child Emacs and return its LCOV report."
  (let* (;; undercover writes no report for a file behind a symlink, such as /var
         ;; on macOS.
         (directory (file-truename (make-temp-file "ert-coverage-test" t)))
         (source-file (expand-file-name "sample.el" directory))
         (lcov-file (expand-file-name "sample.lcov" directory)))
    (unwind-protect
        (progn
          (with-temp-file source-file (insert source))
          (call-process
           (expand-file-name invocation-name invocation-directory) nil nil nil
           "-Q" "--batch" "-l" ert-coverage-test-script
           "--eval" (format "(setq package-user-dir %S)" package-user-dir)
           "--eval" "(package-initialize)"
           "--eval" (format "(ert-coverage-instrument '(%S) %S)"
                            source-file lcov-file)
           "-l" source-file
           "--eval" "(sample-command 1)")
          (with-temp-buffer
            (insert-file-contents lcov-file)
            (buffer-string)))
      (delete-directory directory t))))

(ert-deftest ert-coverage-should-count-body-when-interactive-form-never-runs ()
  (skip-unless (locate-library "undercover"))
  (should (string-match-p
           "^DA:4,[1-9]"
           (ert-coverage-test-measure-source ert-coverage-test-source))))

(ert-deftest ert-coverage-should-report-interactive-form-as-not-covered ()
  (skip-unless (locate-library "undercover"))
  (should (string-match-p
           "^DA:2,0$"
           (ert-coverage-test-measure-source ert-coverage-test-source))))

(provide 'ert-coverage-test)
;;; ert-coverage-test.el ends here
