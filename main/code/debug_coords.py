# -*- coding: utf-8 -*-
"""物品模板校准的源码入口，复用 exe 内置工具，避免重复实现。"""
import argparse
import sys

import screen
import tools


def main(argv=None):
    parser = argparse.ArgumentParser(description='物品坐标与槽位模板校准')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--slot', type=int, help='快捷栏槽号 1～8')
    mode.add_argument('--grid-cell', nargs=2, type=int, metavar=('COL', 'ROW'),
                      help='背包格子列、行（从 0 开始）')
    parser.add_argument('--out', help='BMP 输出路径，默认存入 items/')
    args = parser.parse_args(argv)
    screen.set_dpi_aware()
    if args.slot is not None:
        tools.tool_capture_slot(args.slot, args.out or 'items/slot%d.bmp' % args.slot)
    elif args.grid_cell is not None:
        col, row = args.grid_cell
        tools.tool_capture_cell(col, row, args.out or 'items/cell_%d_%d.bmp' % (col, row))
    else:
        tools.tool_coords()
    return 0


if __name__ == '__main__':
    sys.exit(main())
