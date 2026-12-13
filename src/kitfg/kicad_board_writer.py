"""Write a sandwich board from a placement spec built by kitfg.init_sandwich.

Run with KiCad's bundled Python, which has pcbnew:

    python3 kicad_board_writer.py SPEC.json OUT.kicad_pcb

This script imports nothing from kitfg and keeps to Python 3.9 syntax.
Errors go to stderr on lines starting with ERROR_PREFIX; pcbnew prints its
own noise there when imported headless.
"""

import json
import sys

ERROR_PREFIX = "kicad_board_writer error: "
DEFAULT_PAPER = '(paper "A4")'


class WriterError(Exception):
    pass


def write_board(spec, out_path):
    import pcbnew

    def point(x_mm, y_mm):
        return pcbnew.VECTOR2I(pcbnew.FromMM(x_mm), pcbnew.FromMM(y_mm))

    # PAGE_INFO is not wrapped by SWIG, so the paper size is set in the saved
    # empty board's text and the board is loaded back.
    board = pcbnew.CreateEmptyBoard()
    board.SetCopperLayerCount(spec["copper_layers"])
    if not pcbnew.SaveBoard(out_path, board, True):
        raise WriterError("cannot save the empty board to %s" % out_path)
    with open(out_path, encoding="utf-8") as f:
        text = f.read()
    if text.count(DEFAULT_PAPER) != 1:
        raise WriterError("empty board has no %s line to replace" % DEFAULT_PAPER)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(text.replace(DEFAULT_PAPER, '(paper "%s")' % spec["paper"]))
    board = pcbnew.LoadBoard(out_path)

    origin = point(*spec["origin_mm"])
    board.GetDesignSettings().SetGridOrigin(origin)

    for item in spec["footprints"]:
        fp = pcbnew.FootprintLoad(item["library_dir"], item["name"])
        if fp is None:
            raise WriterError(
                "cannot load footprint %s from %s" % (item["name"], item["library_dir"])
            )
        fp.SetFPID(pcbnew.LIB_ID(item["library"], item["name"]))
        fp.SetReference(item["ref"])
        fp.SetValue(item["value"])
        fp.SetPath(pcbnew.KIID_PATH(item["path"]))
        fp.SetSheetname(item["sheetname"])
        fp.SetSheetfile(item["sheetfile"])
        board.Add(fp)
        fp.SetPosition(origin)
        if item["back"]:
            fp.Flip(origin, pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
        fp.SetOrientationDegrees(item["orientation_deg"])

    label = spec["label"]
    text_item = pcbnew.PCB_TEXT(board)
    text_item.SetText(label["text"])
    text_item.SetLayer(pcbnew.F_SilkS)
    size = pcbnew.FromMM(label["size_mm"])
    text_item.SetTextSize(pcbnew.VECTOR2I(size, size))
    text_item.SetTextThickness(pcbnew.FromMM(label["thickness_mm"]))
    text_item.SetPosition(
        point(
            spec["origin_mm"][0] + label["offset_mm"][0],
            spec["origin_mm"][1] + label["offset_mm"][1],
        )
    )
    board.Add(text_item)

    if not pcbnew.SaveBoard(out_path, board, True):
        raise WriterError("cannot save the board to %s" % out_path)


def main(argv):
    if len(argv) != 3:
        sys.stderr.write(ERROR_PREFIX + "usage: kicad_board_writer.py SPEC.json OUT.kicad_pcb\n")
        return 2
    try:
        with open(argv[1], encoding="utf-8") as f:
            spec = json.load(f)
        write_board(spec, argv[2])
    except Exception as e:  # report every failure, including pcbnew's, on one line
        sys.stderr.write("%s%s: %s\n" % (ERROR_PREFIX, type(e).__name__, e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
