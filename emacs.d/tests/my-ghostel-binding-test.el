;;; my-ghostel-binding-test.el --- Tests for the ghostel block -*- lexical-binding: t; -*-

;;; Commentary:
;; `C-c G' starts the first ghostel of a session, so the key has to be
;; bound before ghostel is loaded.  A `use-package' block that lists only
;; `:map' keys, or that waits on `:after', would leave it undefined.
;;
;; The test reads the `use-package' form from lisp/init-prog.el and
;; evaluates it in an Emacs without ghostel, which is what CI provides.
;; Run with:
;;
;;   emacs -Q --batch -L lisp -l ert \
;;     -l tests/my-ghostel-binding-test.el \
;;     -f ert-run-tests-batch-and-exit

;;; Code:

(require 'ert)
(require 'bind-key)
(require 'cl-lib)
(require 'use-package)

(defconst my-ghostel-binding-test-init-prog-file
  (expand-file-name "../lisp/init-prog.el"
                    (file-name-directory (or load-file-name buffer-file-name)))
  "Init file that carries the ghostel `use-package' block.")

(defun my-ghostel-binding-test--read-use-package-form ()
  "Return the ghostel `use-package' form read from lisp/init-prog.el."
  (with-temp-buffer
    (insert-file-contents my-ghostel-binding-test-init-prog-file)
    (goto-char (point-min))
    ;; A fresh symbol marks the end of the file, which a plain nil could not:
    ;; `read' returns nil for a top-level nil form too.
    (let ((end-of-forms (make-symbol "end-of-forms")))
      (cl-loop for form = (condition-case nil
                              (read (current-buffer))
                            (end-of-file end-of-forms))
               until (eq form end-of-forms)
               when (and (eq (car-safe form) 'use-package)
                         (eq (cadr form) 'ghostel))
               return form))))

(ert-deftest my-ghostel-binding-should-bind-c-c-shift-g-without-ghostel-loaded ()
  ;; Arrange
  (let ((ghostel-form (my-ghostel-binding-test--read-use-package-form))
        (global-map (make-sparse-keymap))
        (after-load-alist (copy-alist after-load-alist))
        (personal-keybindings (copy-sequence personal-keybindings))
        ;; `:ensure' would reach for the package archives.
        (use-package-ensure-function 'ignore))
    (skip-unless (not (featurep 'ghostel)))
    (should ghostel-form)
    ;; Act
    (eval ghostel-form t)
    ;; Assert
    (should (eq (lookup-key global-map (kbd "C-c G")) 'ghostel))))

(provide 'my-ghostel-binding-test)
;;; my-ghostel-binding-test.el ends here
