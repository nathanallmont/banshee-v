// Where you are in the board's menu: MeshCore's own pages, with ours among them.
// Plain C++, so it is tested on a computer.
#pragma once

namespace lite {

class Menu {
public:
  enum Page { SAVINGS, SETTINGS, NODES, ABOUT, kPages };
  enum Then {
    PASS_ON,  // MeshCore's menu must get this key too.
    REDRAW,
    SWITCH,   // Turn the saving at row() on or off.
  };
  static const int kRows = 3;  // The savings listed under Settings.

  // pages: how many MeshCore has. before: how many of them come before ours.
  Menu(int pages, int before) : _pages(pages), _before(before) {}

  bool ours() const { return _ours; }
  Page page() const { return (Page)_page; }
  int row() const { return _row; }
  int dots() const { return _pages + kPages; }
  int dot() const { return _ours ? _before + _page : _theirs < _before ? _theirs : _theirs + kPages; }

  // While ours show, MeshCore's menu stays on the page just before them.
  Then next() {
    if (!_ours) {
      if (_theirs != _before - 1) return theirs(1);
      _ours = true;
      _page = _row = 0;
      return REDRAW;
    }
    if (_page == SETTINGS && _row < kRows - 1) {
      _row++;
      return REDRAW;
    }
    _row = 0;
    if (++_page < kPages) return REDRAW;
    _ours = false;
    return theirs(1);
  }

  Then prev() {
    if (!_ours) {
      if (_theirs == _before % _pages) {
        _ours = true;
        _page = kPages - 1;
      }
      return theirs(-1);
    }
    if (_page == SETTINGS && _row > 0) {
      _row--;
      return REDRAW;
    }
    if (_page == 0) _ours = false;
    else if (--_page == SETTINGS) _row = kRows - 1;
    return REDRAW;
  }

  Then enter() const { return !_ours ? PASS_ON : _page == SETTINGS ? SWITCH : REDRAW; }

private:
  Then theirs(int step) {
    _theirs = (_theirs + _pages + step) % _pages;
    return PASS_ON;
  }

  int _pages, _before;
  int _theirs = 0;
  bool _ours = false;
  int _page = 0, _row = 0;
};

}  // namespace lite
