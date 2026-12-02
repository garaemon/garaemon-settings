;;; my-difftastic.el --- Full-frame side-by-side difftastic view -*- lexical-binding: t; -*-

;;; Commentary:
;; difftastic.el sizes its side-by-side diff for the window that
;; `split-window-sensibly' would create, which is half of the frame.  Each
;; column is then a quarter of the frame wide, and most source lines wrap.
;;
;; The two functions here are the values of
;; `difftastic-requested-window-width-function' and
;; `difftastic-display-buffer-function'.  Together they make difftastic
;; draw across the whole frame, so each side gets half of it.
;;
;; Nothing here loads difftastic.el, so tests/my-difftastic-test.el runs
;; without the package and without the `difft' binary.

;;; Code:

(defconst my-difftastic-wrap-margin-columns 2
  "Columns kept free at the right edge of the frame.
A text terminal draws the continuation glyph in the last column, so a
line as wide as the frame would wrap.")

(defun my-difftastic-request-frame-width ()
  "Return the width, in columns, that difftastic should fill.
The width follows the frame, not the selected window, because
`my-difftastic-display-full-frame' gives the diff the whole frame."
  (- (frame-width) my-difftastic-wrap-margin-columns))

(defun my-difftastic-display-full-frame (buffer-or-name _requested-width)
  "Select BUFFER-OR-NAME in the only window of the selected frame.
The other windows of the frame are deleted."
  (pop-to-buffer buffer-or-name '(display-buffer-full-frame)))

(provide 'my-difftastic)
;;; my-difftastic.el ends here
