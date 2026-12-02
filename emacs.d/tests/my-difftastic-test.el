;;; my-difftastic-test.el --- Tests for the full-frame difftastic view -*- lexical-binding: t; -*-

;;; Commentary:
;; Regression tests for the two functions that make difftastic.el draw its
;; side-by-side diff across the whole frame.
;;
;; 1. `my-difftastic-request-frame-width' must ask for the frame's width
;;    less the margin, whatever window is selected.
;; 2. `my-difftastic-display-full-frame' must leave the difftastic buffer
;;    selected in the only window of the frame.
;;
;; Neither test needs difftastic.el or the `difft' binary.  Run with:
;;
;;   emacs -Q --batch -L lisp -l ert -l tests/my-difftastic-test.el \
;;     -f ert-run-tests-batch-and-exit

;;; Code:

(require 'ert)
(require 'cl-lib)
(require 'my-difftastic)

(ert-deftest my-difftastic-request-frame-width-should-subtract-the-margin ()
  (cl-letf (((symbol-function 'frame-width) (lambda (&optional _frame) 200)))
    (should (= (my-difftastic-request-frame-width)
               (- 200 my-difftastic-wrap-margin-columns)))))

(ert-deftest my-difftastic-request-frame-width-should-ignore-window-splits ()
  (save-window-excursion
    (delete-other-windows)
    (let ((width-before-split (my-difftastic-request-frame-width)))
      (split-window-right)
      (should (= (my-difftastic-request-frame-width) width-before-split)))))

(ert-deftest my-difftastic-display-full-frame-should-leave-one-window ()
  (save-window-excursion
    (with-temp-buffer
      (split-window-right)
      (my-difftastic-display-full-frame (current-buffer) 100)
      (should (one-window-p)))))

(ert-deftest my-difftastic-display-full-frame-should-select-the-buffer ()
  (save-window-excursion
    (with-temp-buffer
      (let ((difftastic-buffer (current-buffer)))
        (my-difftastic-display-full-frame difftastic-buffer 100)
        (should (eq (window-buffer (selected-window)) difftastic-buffer))))))

(provide 'my-difftastic-test)
;;; my-difftastic-test.el ends here
