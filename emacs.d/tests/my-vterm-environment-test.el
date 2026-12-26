;;; my-vterm-environment-test.el --- Tests for the vterm environment -*- lexical-binding: t; -*-

;;; Commentary:
;; libvterm drops SGR 2 (faint), so the prompt suggestions of Claude Code
;; look like typed input in vterm.  lisp/init-prog.el turns them off through
;; `vterm-environment'.
;;
;; The test reads the `use-package' form of vterm instead of evaluating it,
;; because CI does not install vterm.  Run with:
;;
;;   emacs -Q --batch -l ert -l tests/my-vterm-environment-test.el \
;;     -f ert-run-tests-batch-and-exit

;;; Code:

(require 'ert)
(require 'cl-lib)

(defconst my-vterm-environment-test-init-prog-file
  (expand-file-name "../lisp/init-prog.el"
                    (file-name-directory (or load-file-name buffer-file-name)))
  "Init file that carries the vterm `use-package' block.")

(defun my-vterm-environment-test--read-environment ()
  "Return the `vterm-environment' value set in lisp/init-prog.el."
  (with-temp-buffer
    (insert-file-contents my-vterm-environment-test-init-prog-file)
    (goto-char (point-min))
    (re-search-forward "^(use-package vterm$")
    (goto-char (match-beginning 0))
    (let* ((vterm-form (read (current-buffer)))
           (custom-entries (cl-remove-if-not
                            #'consp (cdr (memq :custom vterm-form)))))
      (eval (cadr (assq 'vterm-environment custom-entries)) t))))

(ert-deftest my-vterm-environment-should-disable-claude-prompt-suggestions ()
  (should (member "CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false"
                  (my-vterm-environment-test--read-environment))))

(provide 'my-vterm-environment-test)
;;; my-vterm-environment-test.el ends here
