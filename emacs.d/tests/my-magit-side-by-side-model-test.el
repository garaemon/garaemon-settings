;;; my-magit-side-by-side-model-test.el --- Tests for side-by-side hunk rows -*- lexical-binding: t; -*-

;;; Commentary:
;; Tests for the pure layer behind the side-by-side diff of Magit revision
;; buffers.  The model must:
;;
;; 1. Turn the body lines of a unified hunk into rows, pairing each removed
;;    line with the added line at the same offset of its change block.
;; 2. Number both sides from the hunk header.
;; 3. Format a row into two fixed-width columns, truncating long text.
;;
;; Run with:
;;
;;   emacs -Q --batch -L lisp -l ert \
;;     -l tests/my-magit-side-by-side-model-test.el \
;;     -f ert-run-tests-batch-and-exit

;;; Code:

(require 'ert)
(require 'my-magit-side-by-side-model)

(defun my-magit-side-by-side-model-test--texts (rows side)
  "Return the text of the SIDE cell of every row in ROWS.
SIDE is `left' or `right'.  An empty cell yields nil."
  (mapcar (lambda (row)
            (let ((cell (if (eq side 'left)
                            (my-magit-side-by-side-row-left row)
                          (my-magit-side-by-side-row-right row))))
              (and cell (my-magit-side-by-side-cell-text cell))))
          rows))

;;; Parsing

(ert-deftest my-magit-side-by-side-model-should-show-context-on-both-sides ()
  (let ((rows (my-magit-side-by-side-model-parse-hunk '(" same") 10 20)))
    (should (equal (my-magit-side-by-side-model-test--texts rows 'right)
                   '("same")))))

(ert-deftest my-magit-side-by-side-model-should-number-context-per-side ()
  (let* ((rows (my-magit-side-by-side-model-parse-hunk '(" same") 10 20))
         (row (car rows)))
    (should (equal (list (my-magit-side-by-side-cell-number
                          (my-magit-side-by-side-row-left row))
                         (my-magit-side-by-side-cell-number
                          (my-magit-side-by-side-row-right row)))
                   '(10 20)))))

(ert-deftest my-magit-side-by-side-model-should-pair-a-replaced-line ()
  (let ((rows (my-magit-side-by-side-model-parse-hunk '("-old" "+new") 1 1)))
    (should (equal (list (my-magit-side-by-side-model-test--texts rows 'left)
                         (my-magit-side-by-side-model-test--texts rows 'right))
                   '(("old") ("new"))))))

(ert-deftest my-magit-side-by-side-model-should-leave-the-right-empty-for-extra-removals ()
  (let ((rows (my-magit-side-by-side-model-parse-hunk
               '("-a" "-b" "+x") 1 1)))
    (should (equal (my-magit-side-by-side-model-test--texts rows 'right)
                   '("x" nil)))))

(ert-deftest my-magit-side-by-side-model-should-leave-the-left-empty-for-additions ()
  (let ((rows (my-magit-side-by-side-model-parse-hunk '(" c" "+x" "+y") 1 1)))
    (should (equal (my-magit-side-by-side-model-test--texts rows 'left)
                   '("c" nil nil)))))

(ert-deftest my-magit-side-by-side-model-should-continue-numbers-after-a-change ()
  (let* ((rows (my-magit-side-by-side-model-parse-hunk
                '("-a" "+x" "+y" " c") 5 5))
         (last-row (car (last rows))))
    (should (equal (list (my-magit-side-by-side-cell-number
                          (my-magit-side-by-side-row-left last-row))
                         (my-magit-side-by-side-cell-number
                          (my-magit-side-by-side-row-right last-row)))
                   '(6 7)))))

(ert-deftest my-magit-side-by-side-model-should-drop-the-no-newline-marker ()
  (let ((rows (my-magit-side-by-side-model-parse-hunk
               '("-a" "\\ No newline at end of file" "+a") 1 1)))
    (should (= (length rows) 1))))

(ert-deftest my-magit-side-by-side-model-should-anchor-a-removal-to-the-next-new-line ()
  (let ((rows (my-magit-side-by-side-model-parse-hunk '(" c" "-gone" " d") 1 1)))
    (should (equal (mapcar #'my-magit-side-by-side-row-new-line rows)
                   '(1 2 2)))))

;;; Formatting

(ert-deftest my-magit-side-by-side-model-number-width-should-fit-the-largest-number ()
  (let ((rows (my-magit-side-by-side-model-parse-hunk '(" a") 99 1000)))
    (should (= (my-magit-side-by-side-model-number-width rows) 4))))

(ert-deftest my-magit-side-by-side-model-format-row-should-have-a-fixed-width ()
  (let ((row (car (my-magit-side-by-side-model-parse-hunk '("-old" "+new") 1 1))))
    (should (= (string-width (my-magit-side-by-side-model-format-row row 3 10))
               ;; Two columns of number, space and text, plus the divider.
               (+ (* 2 (+ 3 1 10)) 1)))))

(ert-deftest my-magit-side-by-side-model-format-row-should-truncate-long-text ()
  (let* ((row (car (my-magit-side-by-side-model-parse-hunk
                    '(" 0123456789abcdef") 1 1)))
         (text (my-magit-side-by-side-model-format-row row 1 8)))
    (should (= (string-width text) (+ (* 2 (+ 1 1 8)) 1)))))

(ert-deftest my-magit-side-by-side-model-format-row-should-keep-both-texts ()
  (let* ((row (car (my-magit-side-by-side-model-parse-hunk '("-old" "+new") 1 1)))
         (text (my-magit-side-by-side-model-format-row row 1 10)))
    (should (string-match-p "old.*new" text))))

(ert-deftest my-magit-side-by-side-model-format-row-should-face-a-removed-cell ()
  (let* ((row (car (my-magit-side-by-side-model-parse-hunk '("-old" "+new") 1 1)))
         (text (my-magit-side-by-side-model-format-row row 1 10))
         (position (string-match "old" text)))
    (should (eq (get-text-property position 'font-lock-face text)
                'my-magit-side-by-side-removed))))

(ert-deftest my-magit-side-by-side-model-expand-tabs-should-stop-at-tab-columns ()
  (should (equal (my-magit-side-by-side-model-expand-tabs "a\tb" 4)
                 "a   b")))

(provide 'my-magit-side-by-side-model-test)
;;; my-magit-side-by-side-model-test.el ends here
